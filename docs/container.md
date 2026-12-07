# 方案 B：容器化与网络隔离

状态：**已实施，待本机验证**。决策见第 4 节；实现在 `Dockerfile`、`compose.yaml`、`compose.gpu.yaml`、`docker/`，用法见操作手册 3.6 节。合并前在本机（WSL2 + Docker Engine + NVIDIA）按第 7 节验证。

## 1. 目标

现在的隐私保证靠代码层检查：只有 `llm.py` 联网、模型地址只能是本机或私网、MinerU 锁定本地模式并只监听本机、排版不读网络资源。这些检查都在 doctrans 进程里，挡不住依赖库或 MinerU 自身的意外联网。

方案 B 再加一层操作系统级的保证：**处理书稿的进程所在的网络根本没有出口**。即使某个依赖被投毒、MinerU 某个版本偷偷开了遥测，也发不出去。

## 2. 组件和现状

| 组件 | 需要 GPU | 需要联网 | 现在怎么跑 |
|---|---|---|---|
| doctrans | 否 | 只连模型服务 | 本机 Python 虚拟环境 |
| MinerU 4.3.0 | 是（standard 档） | 只在下载模型时 | `uv tool` 独立环境，本地服务（Unix 套接字 + 127.0.0.1:16580），模型在 `~/.mineru` |
| Ollama | 是 | 只在 `ollama pull` 时 | 本机服务，或局域网里另一台机器 |

doctrans 用子进程调用 `mineru` 命令行，命令行再通过 Unix 套接字找本地服务。所以 doctrans 和 MinerU 最好在同一个容器里，拆开就要共享套接字和文件，复杂度高、收益小。

## 3. 推荐的结构

```
              ┌──────────── dt-internal（internal: true，没有出口）────────────┐
              │                                                              │
  工作区 ──▶ [doctrans + MinerU]  ── http://ollama:11434 ──▶  [ollama]      │
  (inbox/configs/work)  非 root、只读根文件系统                  GPU、模型卷   │
              │          cap_drop: ALL、no-new-privileges                    │
              └──────────────────────────────────────────────────────────────┘

  一次性 setup profile（有出口的普通网络）：只在全新机器上下载 MinerU 模型，完成后退出。
  Ollama 模型始终在宿主机上下载（ollama pull），容器只读挂载（D7）
```

下面是最初的草稿，实际文件以仓库里的 `compose.yaml` 为准（第 8 节记录了实施时的调整）：

```yaml
networks:
  dt-internal: {internal: true}          # 容器之间互通，出不了宿主机
  setup: {}                              # 只给一次性下载任务用

services:
  doctrans:
    build: .                             # 基础镜像按 digest 钉死；Python 依赖用 --require-hashes 装
    user: "1000:1000"
    read_only: true
    tmpfs: [/tmp]
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    networks: [dt-internal]
    environment:
      DOCTRANS_HOME: /data
    volumes:
      - ${DOCTRANS_DATA:-~/doctrans-data}:/data          # 工作区（读写）
      - mineru-home:/home/app/.mineru                   # MinerU 模型（setup 时写入）和 blobs
    deploy:
      resources:
        reservations:
          devices: [{driver: nvidia, count: 1, capabilities: [gpu]}]

  ollama:
    image: ollama/ollama@sha256:...      # 按 digest 钉死
    networks: [dt-internal]
    environment:
      OLLAMA_NUM_PARALLEL: "4"           # 与配置 parallel 一致（doctor 在容器里也会核对）
    volumes: ["${OLLAMA_MODELS_DIR}:/root/.ollama/models:ro"]   # 宿主机已下载的模型（D1、D7）
    deploy: {resources: {reservations: {devices: [{driver: nvidia, count: 1, capabilities: [gpu]}]}}}

  setup:                                 # docker compose --profile setup run --rm setup
    profiles: [setup]
    build: .
    networks: [setup, dt-internal]
    volumes: [mineru-home:/home/app/.mineru]
    command: ["mineru-kit", "models", "download", "--tier", "standard"]

volumes: {mineru-home: {}}
```

日常用法：`docker compose run --rm doctrans dt inbox --fg`（容器里用前台模式，容器本身就是后台）。配置里的模型地址写 `http://ollama:11434/v1/chat/completions`，它解析到私网地址，现有的地址检查照常放行。

## 4. 决策记录

| # | 问题 | 决定 |
|---|---|---|
| D0 | doctrans 和 MinerU 是否同一容器 | **同一容器**（2026-12-07 确认） |
| D1 | Ollama 放哪 | **放进 compose，和 doctrans 一样隔离**。Ollama 容器挂载宿主机已有的模型目录，直接用宿主机本地已下载的模型，不重复下载 |
| D2 | 运行环境 | **主环境：WSL2 / Linux + Docker Engine + NVIDIA Container Toolkit**，用高性能独立显卡。一般不用 Docker Desktop（商业许可） |
| D3 | 和本机安装的关系 | 容器方式是可选的第二种运行方式，本机安装保留 |
| D4 | 镜像怎么来 | 先本地构建（建议，待确认） |
| D5 | 单显卡显存 | 保持先解析、后翻译的串行流程；必要时给 Ollama 设 `OLLAMA_KEEP_ALIVE` |
| D6 | macOS | **Mac 继续本机安装**（doctrans + MinerU 本机运行，MinerU 用 Apple 显卡），不用容器：Mac 上的容器用不到 Apple 显卡。翻译用 Mac 本机 Ollama 或局域网里的 Windows 显卡机，现有的地址检查照常生效（2026-12-07 确认） |
| D7 | 宿主机的 Ollama 服务 | 用容器方式时**停掉宿主机的 ollama 服务**（`sudo systemctl stop ollama`、`sudo systemctl disable ollama`），避免多占一份显存、两边同时写模型目录。模型目录只读挂载进 Ollama 容器；下载新模型时临时启动宿主机服务 `ollama pull`，再停掉（2026-12-07 确认） |

### 4.1 按环境切换的设置

容器方式只用于 WSL2 / Linux（D6）。同一份 `compose.yaml`，用 `.env` 和 compose profile 区分 Ollama 在哪。doctrans 容器里的模型地址始终是 `http://ollama:11434/v1/chat/completions`，换环境不用改书的配置。

| 设置（`.env`） | 含义 | 默认：Ollama 在 compose 里 | 可选：Ollama 在局域网另一台机器 |
|---|---|---|---|
| `COMPOSE_PROFILES` | 用哪种 Ollama | `ollama-gpu`：compose 里的 Ollama 容器，用 NVIDIA 显卡 | `ollama-gateway`：转发到容器外的那一个 Ollama |
| `OLLAMA_MODELS_DIR` | 宿主机的 Ollama 模型目录，挂进 Ollama 容器 | systemd 安装是 `/usr/share/ollama/.ollama/models`，用户安装是 `~/.ollama/models` | 不用 |
| `OLLAMA_UPSTREAM` | 网关转发的目标 | 不用 | `192.168.x.x:11434`（局域网里的显卡机） |
| `MINERU_HOME` | MinerU 模型和 blobs 目录 | `~/.mineru` | `~/.mineru` |
| `DOCTRANS_DATA` | 工作区 | `~/doctrans-data` | `~/doctrans-data` |
| `UID` / `GID` | doctrans 容器的用户 | 宿主机当前用户（`id -u` / `id -g`） | 同左 |

**网关模式**（Ollama 不在本机时）：`ollama-gateway` 是一个极小的转发容器（如 socat），同时接入没有出口的 `dt-internal` 和一个普通网络，网络别名也叫 `ollama`，只把 11434 端口转发到 `OLLAMA_UPSTREAM` 这一个地址。doctrans 容器仍然只在 `dt-internal` 上，它唯一能到的外部地址就是这个 Ollama。隔离程度和 GPU 模式相同：书稿只能到达这个 Ollama。

```yaml
  ollama-gpu:
    profiles: [ollama-gpu]
    image: ollama/ollama@sha256:...
    networks: {dt-internal: {aliases: [ollama]}}
    volumes: ["${OLLAMA_MODELS_DIR}:/root/.ollama/models:ro"]   # 宿主机已下载的模型，只读
    environment: {OLLAMA_NUM_PARALLEL: "4"}
    deploy: {resources: {reservations: {devices: [{driver: nvidia, count: 1, capabilities: [gpu]}]}}}

  ollama-gateway:
    profiles: [ollama-gateway]
    image: alpine/socat@sha256:...
    command: ["TCP-LISTEN:11434,fork,reuseaddr", "TCP:${OLLAMA_UPSTREAM}"]
    networks: {dt-internal: {aliases: [ollama]}, egress: {}}
    read_only: true
    cap_drop: [ALL]
```

## 5. 实施步骤（决策后）

1. `Dockerfile`：基础镜像按 digest 钉死；装 Pango 和中文字体；`uv pip install --require-hashes -r requirements.txt` 装 doctrans 依赖，MinerU 用单独的锁定清单（同样带哈希）装到同一镜像；非 root 用户。
2. `compose.yaml`：如上。`.gitignore` 白名单加 `Dockerfile`、`compose.yaml`。
3. 隔离验证写成测试脚本：在 doctrans 容器里尝试连公网（应失败）、连 `ollama:11434`（应成功）；跑一次 `doctrans doctor`。
4. CI：构建镜像（不含 GPU），容器里跑现有测试，再跑第 3 步的出口测试；Dependabot 加 `docker` 生态，跟踪基础镜像 digest。
5. 文档：操作手册加「容器方式」一节；README 加简短说明。
6. 真机验证：用一本公开文档完整跑一遍（解析、翻译、排版），对比本机方式的质检报告。

估计工作量：第 1–5 步一到两天；第 6 步取决于模型下载和真机时间。

## 6. 风险

- MinerU 在容器里的 GPU 支持和模型路径没有实测过，第 6 步可能暴露需要调整的地方（如 `--shm-size`）。
- 镜像体积大（torch + CUDA），首次构建慢，磁盘占用多（磁盘预检不覆盖 Docker 的存储目录）。
- 容器里用 `dt` 后台模式意义不大：用 `--fg`，由 `docker compose run -d` 或 `docker compose up` 托管。完成通知的桌面弹窗在容器里不可用，改用 `DOCTRANS_NOTIFY_CMD`（而容器没有出口，只能通知到同一网络里的服务，或写文件由宿主机监控）。

## 7. 本机验证时要实测的点

决策都已定。下面几项只能在真机上确认，实施时逐项验证并把结果写回本节：

| # | 要确认什么 | 预期 / 不符合时怎么办 |
|---|---|---|
| V1 | Ollama 容器只读挂载宿主机模型目录后能否正常加载模型 | 预期可以。不行时改为读写挂载，并保证宿主机服务停着（D7） |
| V2 | systemd 安装的模型目录属于 `ollama` 用户，容器能否读 | Ollama 容器以 root 运行，只读挂载可以读；不行时给目录加组读权限 |
| V3 | MinerU 在容器里能否用上 GPU、解析速度和本机安装是否一致 | 用同一份公开 PDF 对比耗时；可能需要 `shm_size: 8gb` |
| V4 | 宿主机已有的 `~/.mineru` 模型直接挂载能否用 | 预期可以，不需要 setup 联网下载；只有全新机器才跑 setup profile |
| V5 | 隔离：doctrans 容器连公网失败、连 `ollama:11434` 成功；MinerU 只监听本机 | 写成脚本，CI 里也跑（不含 GPU） |
| V6 | 成品一致：同一本书容器方式和本机方式的质检报告（页数、书签数、残留标记）一致 | 不一致时先查字体（容器里装 Noto Sans CJK，本机 WSL 用微软雅黑） |

镜像来源（D4）：先本地构建；以后需要再考虑发布到 GHCR。

## 8. 实施记录（2026-12-07）

实施时在没有 GPU 的 Linux 环境里实测过的结论，和对草稿的调整：

- **MinerU 4.3.0 不依赖 torch**：用 onnxruntime 和 llama.cpp，镜像不含 apt 依赖时约 1.6GB，比估计的 10GB 小得多。GPU 加速可能走 Vulkan（onnxruntime 的 WebGPU 执行器），所以 `compose.gpu.yaml` 给 doctrans 容器开了 `graphics` 能力；能否真的用上 GPU 是 V3 要验证的。
- **MinerU 的设置存在 `~/.mineru/config.yaml`**：挂载宿主机的 `~/.mineru`，本地模式和遥测设置随之带进容器。只读根文件系统、非 root 用户下服务能正常启动。目录必须只有本人可写，否则 MinerU 拒绝启动（安全设计，文档已注明）。
- **不打包安装 doctrans**：打包要临时下载 setuptools，版本不受锁定清单约束；改为把源码放进 `PYTHONPATH`。依赖用 pip 按带哈希的锁定清单安装（不额外引入 uv 镜像）。
- **模型地址**：新增环境变量 `DOCTRANS_LLM_URL`，优先于配置里的 `[llm] url`，容器里指向 `http://ollama:11434`，宿主机生成的配置不用改。
- **MinerU 命令**：容器设置 `DOCTRANS_MINERU_BIN=mineru`，覆盖配置里可能指向宿主机的 `[mineru] bin` 绝对路径，原配置不用改。
- **Ollama 容器**：模型目录只读挂载时，目录里必须已有 `blobs/` 和 `manifests/`（宿主机下载过模型就有）；加了 `OLLAMA_NOPRUNE=1`（启动不清理）和 `OLLAMA_NO_CLOUD=1`（关掉默认开启的云端模型功能，书稿不能发往 ollama.com）。
- **隔离实测通过（V5 部分）**：两种模式下 doctrans 容器连不上公网（IP 直连和域名都不行），连得上 `ollama:11434`；网关模式只转发到 `OLLAMA_UPSTREAM`。CI 的 `Container` 工作流每次改动和每周都会重测。
- 未实测：GPU（V1–V3）、真实文档（V6），以及完整镜像里的排版（实测环境拿不到 Debian 软件源，由 CI 构建验证）。


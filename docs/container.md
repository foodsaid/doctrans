# 方案 B：容器化与网络隔离（待决策）

状态：**方案已定大方向，未实施**。D1–D3 已决策（见第 4 节），实施前在本机充分验证；第 7 节是剩下的待决问题。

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

  一次性 setup profile（有出口的普通网络）：下载 MinerU 模型、ollama pull，完成后退出
```

`compose.yaml` 要点（草稿，未验证）：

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
    volumes: [ollama-models:/root/.ollama]
    deploy: {resources: {reservations: {devices: [{driver: nvidia, count: 1, capabilities: [gpu]}]}}}

  setup:                                 # docker compose --profile setup run --rm setup
    profiles: [setup]
    build: .
    networks: [setup, dt-internal]
    volumes: [mineru-home:/home/app/.mineru]
    command: ["sh", "-c", "mineru-kit models download --tier standard && curl -s http://ollama:11434/api/pull -d '{\"model\":\"qwen3.8:27b\"}'"]

volumes: {mineru-home: {}, ollama-models: {}}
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

### 4.1 按环境切换的设置

同一份 `compose.yaml`，用 `.env` 和 compose profile 区分环境。doctrans 容器里的模型地址始终是 `http://ollama:11434/v1/chat/completions`，换环境不用改书的配置。

| 设置（`.env`） | 含义 | WSL2 / Linux（主环境） | macOS |
|---|---|---|---|
| `COMPOSE_PROFILES` | 用哪种 Ollama | `ollama-gpu`：compose 里的 Ollama 容器，用 NVIDIA 显卡 | `ollama-gateway`：转发到容器外的 Ollama |
| `OLLAMA_MODELS_DIR` | 宿主机的 Ollama 模型目录，挂进 Ollama 容器 | systemd 安装是 `/usr/share/ollama/.ollama/models`，用户安装是 `~/.ollama/models` | 不用 |
| `OLLAMA_UPSTREAM` | 网关转发的目标 | 不用 | `host.docker.internal:11434`（Mac 本机用 Metal 跑的 Ollama），或 `192.168.x.x:11434`（局域网里的 Windows 显卡机） |
| `MINERU_HOME` | MinerU 模型和 blobs 目录 | `~/.mineru` | `~/.mineru` |
| `DOCTRANS_DATA` | 工作区 | `~/doctrans-data` | `~/doctrans-data` |
| `MINERU_DEVICE` | MinerU 用的设备 | `cuda` | `cpu`（容器里用不到 Apple 显卡，见第 7 节） |

**网关模式**（macOS）：`ollama-gateway` 是一个极小的转发容器（如 socat），同时接入没有出口的 `dt-internal` 和一个普通网络，网络别名也叫 `ollama`，只把 11434 端口转发到 `OLLAMA_UPSTREAM` 这一个地址。doctrans 容器仍然只在 `dt-internal` 上，它唯一能到的外部地址就是这个 Ollama。隔离程度和 GPU 模式相同：书稿只能到达这个 Ollama。

```yaml
  ollama-gpu:
    profiles: [ollama-gpu]
    image: ollama/ollama@sha256:...
    networks: {dt-internal: {aliases: [ollama]}}
    volumes: ["${OLLAMA_MODELS_DIR}:/root/.ollama/models"]   # 宿主机已下载的模型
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

## 7. 还需要决策的问题

| # | 问题 | 背景 | 建议 |
|---|---|---|---|
| Q1 | macOS 上 MinerU 也进容器吗 | macOS 上的容器（Docker Desktop、Colima 都一样）用不到 Apple 显卡，MinerU 只能用 CPU 跑，standard 档解析一本书可能慢几倍到十几倍 | macOS 上 **MinerU 和 doctrans 继续用本机安装**（MinerU 本机能用 Metal），只在 WSL2/Linux 上用容器。若坚持 Mac 也用容器，需先实测 CPU 解析速度 |
| Q2 | macOS 的容器运行时 | Docker Desktop 有商业许可限制（你提到一般不用）；Colima（MIT 许可）可替代，compose 用法相同 | 若 Q1 选「Mac 也用容器」，用 **Colima**；验证 `host.docker.internal` 在 Colima 下可用（不可用时改填宿主机网关 IP） |
| Q3 | 宿主机的 Ollama 服务怎么处理 | Ollama 容器挂载宿主机的模型目录。宿主机的 ollama 服务若同时运行，会多占一份显存，且两者同时写模型目录（如 `ollama pull`）可能冲突 | 用容器方式时 **停掉宿主机的 ollama 服务**（`sudo systemctl stop ollama`）；模型目录在容器里只读挂载，下载新模型仍在宿主机上做。只读挂载能否正常加载需实测 |
| Q4 | 文件属主 | systemd 安装的模型目录属于 `ollama` 用户；doctrans 容器用 uid 1000 写工作区 | Ollama 容器只读挂载，不涉及属主；doctrans 容器的 uid 取宿主机当前用户（`.env` 里 `UID`/`GID`） |
| Q5 | 第一次 setup 的出口 | 下载 MinerU 模型、构建镜像要联网；模型已在宿主机时可直接挂载 | 宿主机已有 `~/.mineru` 模型时 **直接挂载，不需要 setup 联网**；只有全新机器才跑 setup profile |

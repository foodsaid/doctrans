# 方案 B：容器化与网络隔离（待决策）

状态：**方案，未实施**。下面「需要决策」一节的几个问题定下来之后再动手。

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

## 4. 需要决策

| # | 问题 | 选项 | 建议 |
|---|---|---|---|
| D1 | Ollama 放哪 | A. 放进 compose，和 doctrans 同在没有出口的网络里<br>B. 继续用宿主机或局域网里的 Ollama | **A**：只有这样才是完整隔离。选 B 时，没有出口的网络连不到宿主机，只能改用普通网络再用防火墙（`DOCKER-USER` 链）只放行那一个地址，规则要自己维护，隔离程度降一档 |
| D2 | 运行环境 | A. WSL2 里装 Docker Engine + NVIDIA Container Toolkit<br>B. Windows 上的 Docker Desktop（WSL2 后端） | 取决于你现在的机器。两种都支持 GPU；A 少一层，路径和权限更直接。**需要你确认现有环境和显卡** |
| D3 | 和本机安装的关系 | A. 容器方式作为可选的第二种运行方式，本机安装保持不变<br>B. 以后只支持容器方式 | **A**：macOS 上 Docker 不能用 NVIDIA GPU，原生安装仍要保留 |
| D4 | 镜像怎么来 | A. 本地 `docker compose build`<br>B. CI 构建后发布到 GHCR（带来源证明） | 先 **A**；镜像含 torch 等，约 10GB，发布到 GHCR 价值不大，等有第二个使用者再说 |
| D5 | 单显卡上的显存 | MinerU 和 Ollama 同时占显存 | 现在流程本来就是先解析完再翻译。容器方式下保持串行；显存不够时给 Ollama 设 `OLLAMA_KEEP_ALIVE=5m`，解析阶段模型会自动卸载 |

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

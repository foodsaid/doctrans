# doctrans + MinerU 同一个镜像（方案 B，见 docs/container.md）。只在 WSL2 / Linux 上用；macOS 用本机安装。
# 供应链：基础镜像按 digest 钉死；Python 依赖全部按带哈希的锁定清单安装（--require-hashes），
# doctrans 本身不打包安装（打包要临时下载 setuptools，版本不受锁定清单约束），直接把源码放进 PYTHONPATH。
# 升级：改下面的 digest（Dependabot 会提 PR）；MinerU 版本按 docs/dependencies.md 验证后重新生成 docker/requirements-mineru.txt。

FROM python:3.15-slim-bookworm@sha256:498829c717b1e59fc42f0e7865eafe4e04ca0f70a3769d4ae70ba218df54507c

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 排版（Pango）、中文字体；MinerU 的图像库需要 libGL、glib、OpenMP
RUN apt-get update \
 && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 fonts-noto-cjk \
        libgl1 libglib2.0-0 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

# MinerU 装在自己的虚拟环境里（相当于本机的 uv tool install），和 doctrans 的依赖互不影响
COPY docker/requirements-mineru.txt /opt/req/requirements-mineru.txt
RUN python -m venv /opt/mineru \
 && /opt/mineru/bin/pip install --require-hashes --no-deps -r /opt/req/requirements-mineru.txt

COPY requirements.txt /opt/req/requirements.txt
RUN python -m venv /opt/doctrans \
 && /opt/doctrans/bin/pip install --require-hashes --no-deps -r /opt/req/requirements.txt

COPY pyproject.toml /opt/src/pyproject.toml
COPY docker/isolation_check.py /opt/check/isolation_check.py
COPY doctrans /opt/src/doctrans

# 运行时用户由 compose 按宿主机 uid/gid 指定（工作区文件属主不变）；HOME 在 compose 里挂 tmpfs，
# 其中 ~/.mineru 挂宿主机目录（模型、MinerU 设置、文档副本 blobs）
ENV HOME=/home/app \
    PYTHONPATH=/opt/src \
    PATH=/opt/doctrans/bin:/opt/mineru/bin:/usr/local/bin:/usr/bin:/bin \
    DOCTRANS_HOME=/data
RUN mkdir -p /home/app /data && chmod 1777 /home/app /data
WORKDIR /data

ENTRYPOINT ["python", "-m", "doctrans"]
CMD ["status"]

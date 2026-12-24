#!/bin/sh
# doctrans 一键安装（macOS / Linux / WSL2）。在终端执行：sh install.sh [--yes]
#
# 做的事（每一步都能重复执行）：
#   1. 检查 uv 和 Pango；没有时用 Homebrew 安装（先问）
#   2. 从 GitHub Release 下载 doctrans 安装包和锁定清单，按 SHA256SUMS 校验；装了 gh 并已登录时再校验来源证明
#      （证明这些文件由本仓库的发布流程构建），装进独立环境（依赖按哈希安装，--require-hashes），把 dt、doctrans 放到 ~/.local/bin
#   3. 安装已验证版本的 MinerU，它的依赖按 Release 里的锁定清单 requirements-mineru.txt 定版本、按哈希装；下载它的模型（约 2 GB，先问）
#   4. 本机配置：把 MinerU 锁成本地模式、关遥测，建工作区，检查环境（dt setup，不联网）
#
# 只连 GitHub Release、PyPI（uv 装依赖）和 MinerU 的模型下载地址。不改 shell 配置文件，不需要 sudo。
# 环境变量：DOCTRANS_VERSION（默认下面的版本）、DOCTRANS_PREFIX（安装位置）、DOCTRANS_BIN（命令放哪）、
#   DOCTRANS_REQUIRE_ATTESTATION=1（没法校验来源证明时停下，不跳过）。
set -eu

VERSION="${DOCTRANS_VERSION:-1.1.2}"
MINERU_VERSION="4.5.0"
REPO="foodsaid/doctrans"
RELEASE="https://github.com/$REPO/releases/download/v$VERSION"
PREFIX="${DOCTRANS_PREFIX:-$HOME/.local/share/doctrans}"
BIN="${DOCTRANS_BIN:-$HOME/.local/bin}"
YES=0
[ "${1:-}" = "--yes" ] && YES=1
ORIGINAL_PATH="$PATH"

say() { printf '\n==> %s\n' "$*"; }
fail() { printf '\n✗ %s\n' "$*" >&2; exit 1; }
ask() {
    [ "$YES" = 1 ] && return 0
    printf '%s [y/N] ' "$1"
    read -r answer </dev/tty || return 1
    [ "$answer" = y ] || [ "$answer" = Y ]
}

say "1/4 检查工具"
if ! command -v uv >/dev/null 2>&1 && command -v brew >/dev/null 2>&1 && ask "需要 uv（管理 Python 和依赖），现在执行 brew install uv？"; then
    brew install uv
fi
command -v uv >/dev/null 2>&1 || fail "需要 uv（管理 Python 和依赖）。macOS：brew install uv；其他系统见 https://docs.astral.sh/uv/getting-started/installation/ ，装好后重新执行本脚本"
command -v curl >/dev/null 2>&1 || fail "需要 curl"
case "$(uname -s)" in
    Darwin)
        command -v brew >/dev/null 2>&1 || fail "macOS 上排版要用 Pango，请先安装 Homebrew（https://brew.sh），再重新执行本脚本"
        if brew list pango >/dev/null 2>&1; then
            echo "Pango 已安装 ✓"
        elif ask "排版需要 Pango，现在执行 brew install pango？"; then
            brew install pango
        else
            fail "没装 Pango：之后执行 brew install pango 再重新执行本脚本"
        fi
        SUMCHECK="shasum -a 256 -c -" ;;
    *)
        if command -v ldconfig >/dev/null 2>&1 && ! ldconfig -p 2>/dev/null | grep -q libpango-1.0; then
            echo "没找到 Pango：请用系统包管理器安装（如 sudo apt install libpango-1.0-0 libpangoft2-1.0-0），装完再执行一次本脚本"
        fi
        SUMCHECK="sha256sum -c -" ;;
esac

say "2/4 安装 doctrans $VERSION"
TMP="$(mktemp -d)"
DONE=0
# macOS 自带的 bash 3.2 出错中止时，退出码会被 trap 里最后一条命令盖掉：没走到结尾就一律算失败
trap 'rm -rf "$TMP"; [ "$DONE" = 1 ] || exit 1' EXIT
WHEEL="doctrans-$VERSION-py3-none-any.whl"
for f in "$WHEEL" requirements.txt SHA256SUMS; do
    curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$TMP/$f" "$RELEASE/$f" || fail "下载 $RELEASE/$f 失败"
done
FILES="$WHEEL requirements.txt"
# MinerU 的锁定清单从 1.0.0 起随 Release 发布；更早的版本没有，MinerU 按原来的方式安装
if curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$TMP/requirements-mineru.txt" "$RELEASE/requirements-mineru.txt" 2>/dev/null; then
    FILES="$FILES requirements-mineru.txt"
else
    rm -f "$TMP/requirements-mineru.txt"
fi
# shellcheck disable=SC2086  # FILES 是空格分隔的文件名列表，要拆开
PATTERN="$(printf '%s\n' $FILES | sed 's/\./\\./g' | paste -sd '|' -)"
# shellcheck disable=SC2086
# 每个文件都要在 SHA256SUMS 里：只校验到其中一部分时 sha256sum 也会成功
[ "$(grep -cE "  ($PATTERN)\$" "$TMP/SHA256SUMS")" = "$(printf '%s\n' $FILES | wc -l | tr -d ' ')" ] \
    || fail "SHA256SUMS 里缺少 $FILES 中某个文件的校验值，已停止"
(cd "$TMP" && grep -E "  ($PATTERN)\$" SHA256SUMS | $SUMCHECK) || fail "校验失败：下载的文件和 Release 里的 SHA256SUMS 对不上，已停止"
# 来源证明：SHA256SUMS 和安装包来自同一个 Release，只防传输出错；来源证明由 GitHub 签发，Release 被替换也能发现
if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    for f in $FILES; do
        gh attestation verify "$TMP/$f" --repo "$REPO" --signer-workflow "$REPO/.github/workflows/release.yml" >/dev/null \
            || fail "来源证明校验失败：$f 不是本仓库的发布流程构建的，已停止"
    done
    echo "来源证明 ✓（$FILES 由 $REPO 的发布流程构建）"
elif [ "${DOCTRANS_REQUIRE_ATTESTATION:-}" = 1 ]; then
    fail "要求校验来源证明（DOCTRANS_REQUIRE_ATTESTATION=1），但没装 gh 或没登录（gh auth login）"
else
    echo "跳过来源证明校验（没装 GitHub CLI 或没登录）。想校验：装 gh、gh auth login 后重新执行本脚本"
fi
rm -rf "$PREFIX/venv"
mkdir -p "$PREFIX" "$BIN"
uv venv --quiet --python 3.12 "$PREFIX/venv"
uv pip install --quiet --python "$PREFIX/venv/bin/python" --require-hashes -r "$TMP/requirements.txt"
uv pip install --quiet --python "$PREFIX/venv/bin/python" --no-deps "$TMP/$WHEEL"
ln -sf "$PREFIX/venv/bin/doctrans" "$BIN/doctrans"
ln -sf "$PREFIX/venv/bin/dt" "$BIN/dt"
echo "doctrans $VERSION → $BIN/dt ✓"

# 锁定清单跟着 doctrans 的版本走：装别的版本（DOCTRANS_VERSION）或脚本比 Release 新时，MinerU 以清单里的版本为准
if [ -f "$TMP/requirements-mineru.txt" ]; then
    locked="$(sed -n 's/^mineru==\([0-9.]*\).*/\1/p' "$TMP/requirements-mineru.txt")"
    MINERU_VERSION="${locked:-$MINERU_VERSION}"
fi
say "3/4 MinerU ${MINERU_VERSION}（本地解析）"
current="$(mineru --version 2>/dev/null | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1 || true)"
if [ "$current" = "$MINERU_VERSION" ]; then
    echo "MinerU $current 已安装 ✓"
else
    if [ -f "$TMP/requirements-mineru.txt" ]; then
        # uv tool 不校验约束文件里的哈希：先按锁定清单定好每个依赖的版本装上，再按哈希重装一遍（对不上就停），
        # 并删掉清单里没有的包（如旧版本带进来的 gradio、orjson，见 docs/dependencies.md）
        uv tool install --quiet --force --python 3.12 -c "$TMP/requirements-mineru.txt" "mineru==$MINERU_VERSION"
        uv pip sync --quiet --python "$(uv tool dir)/mineru/bin/python" --require-hashes --reinstall \
            "$TMP/requirements-mineru.txt" || fail "MinerU 的依赖和锁定清单的哈希对不上，已停止"
    else
        uv tool install --quiet --force --python 3.12 "mineru==$MINERU_VERSION"
    fi
fi
TOOL_BIN="$(uv tool dir --bin 2>/dev/null || echo "$HOME/.local/bin")"
PATH="$BIN:$TOOL_BIN:$PATH"
export PATH
# 升级 MinerU 后可能要换一套模型：看当前版本要用的齐不齐，不看目录是不是空的
if mineru-kit models verify --tier standard >/dev/null 2>&1; then
    echo "MinerU 的模型已下载 ✓"
elif ask "下载 MinerU 的模型（全新约 2 GB，升级只补缺的）？不下载的话第一次解析时自动下载"; then
    mineru-kit models download --tier standard
fi

say "4/4 本机配置和环境检查"
if "$BIN/dt" --help 2>/dev/null | grep -q "[{,]setup[,}]"; then
    "$BIN/dt" setup || true
else  # 0.8.0 还没有 dt setup：直接做它的 MinerU 那两步
    mkdir -p "$HOME/.mineru" "${DOCTRANS_HOME:-$HOME/doctrans-data}/inbox"
    (cd "$HOME/.mineru" && mineru server start >/dev/null 2>&1 || true)
    mineru config set parse_server.local.mode managed
    mineru telemetry disable
    "$BIN/doctrans" doctor || true
fi

# shellcheck disable=SC2016  # 提示里原样印出 $PATH 给用户复制
case ":$ORIGINAL_PATH:" in
    *":$BIN:"*) ;;
    *) printf '\n提示：%s 不在 PATH 里。把这一行加进 ~/.zshrc 或 ~/.bashrc，再开一个新终端：\n  export PATH="%s:$PATH"\n' "$BIN" "$BIN" ;;
esac
printf '\n完成。把书放进 %s/inbox，然后执行：dt "书名.pdf"\n' "${DOCTRANS_HOME:-$HOME/doctrans-data}"
DONE=1

"""装好之后的全流程冒烟检查：生成一份合成 PDF，用本机真实的 MinerU 解析，由脚本自带的假模型服务「翻译」，排出中文 PDF。
不需要 Ollama 和显卡，不接触任何真实文档，只连 127.0.0.1。用装好的 doctrans 环境里的 Python 执行：
    ~/.local/share/doctrans/venv/bin/python scripts/fresh_install_check.py <dt 命令的路径>
CI 用它在干净的 macOS、Windows 运行机上验证一键安装（.github/workflows/fresh-install.yml）。"""
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pymupdf as fitz

MODEL = "qwen4"
BODY = ("This handbook explains how a small workshop keeps its tools in order. Every tool has a place on the wall, "
        "and every place has a label. When a tool is returned, the keeper checks it and writes the date in the register. ")


class FakeModel(http.server.BaseHTTPRequestHandler):
    """OpenAI 兼容的最小服务：每段回一句中文，标题和列表符号照原文。"""

    def reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({"data": [{"id": MODEL}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        try:
            items = json.loads(body["messages"][-1]["content"])
            marker = lambda text: re.match(r"(?:#+ |[-•] |\d+\. )?", text).group()
            content = json.dumps([{"i": x["i"], "zh": marker(x["src"]) + "这是安装检查用的中文译文。"} for x in items])
        except (ValueError, TypeError, KeyError):
            content = "好"  # 预热请求
        self.reply({"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})

    def log_message(self, *args):
        pass


def make_book(path):
    doc, toc = fitz.open(), []
    for n in range(1, 4):
        page = doc.new_page(width=420, height=595)
        page.insert_text((50, 70), f"Chapter {n} Keeping Tools", fontsize=18)
        page.insert_textbox(fitz.Rect(50, 100, 370, 540), (BODY * 3 + "\n\n") * 2, fontsize=10)
        toc.append([1, f"Chapter {n} Keeping Tools", n])
    doc.set_toc(toc)
    doc.save(path)


def main(dt):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        home = Path(tmp)
        env = {**os.environ, "DOCTRANS_HOME": tmp, "DOCTRANS_NOTIFY": "off", "PYTHONUTF8": "1",
               "DOCTRANS_LLM_URL": f"http://127.0.0.1:{server.server_port}/v1/chat/completions"}
        (home / "inbox").mkdir()
        make_book(home / "inbox" / "check.pdf")
        # 默认动作：体检、生成配置、解析、翻译、排版、质检，前台运行
        (home / "doctrans.toml").write_text(f'[llm]\nmodel = "{MODEL}"\n', encoding="utf-8")
        subprocess.run([dt, "translate", "check.pdf", "--fg"], env=env, cwd=tmp, check=True)
        out = home / "work" / "check"
        source = "".join(p.read_text(encoding="utf-8") for p in out.glob("source_*.md"))
        assert "Keeping Tools" in source and "register" in source, "MinerU 没有解析出正文"
        with fitz.open(out / "zh.pdf") as pdf:
            text, outline = "".join(page.get_text() for page in pdf), pdf.get_toc()
        assert "安装检查用的中文译文" in re.sub(r"\s+", "", text), "成品里没有中文（缺中文字体？）"
        assert len(outline) >= 3, f"成品书签不对：{outline}"
        print(f"全流程通过 ✓（解析 {len(source)} 字符，成品 {(out / 'zh.pdf').stat().st_size // 1024} KB，书签 {len(outline)} 条）")


if __name__ == "__main__":
    main(str(Path(sys.argv[1]).expanduser().absolute()))

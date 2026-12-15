"""由 MinerU 自己的 Python 运行（见 parse.Reader），不要在 doctrans 里导入：常驻进程，反复读文档库里的块。

`mineru read` 每读一块都要重新启动 Python、载入 MinerU，本地服务还要把整本书的解析结果重新读一遍，千页的书每块要一秒多。
这里用的是本地服务处理 `mineru read` 的同一个类（ContentReadService），只多做一件事：解析结果载入一次后留着。
只读 ~/.mineru 里的文档库，不联网，也不经过本地服务。

从标准输入逐行收 {"locator": …, "output": 图片路径或 null}，向标准输出逐行回 {"ok": true, "text": …}
或 {"ok": false, "error": …}。"""
import asyncio
import json
import os
import shutil
import sys


def open_library():
    """按 MinerU 自己的配置打开文档库，返回读取服务。"""
    from mineru.config import get_config
    from mineru.doclib.core.db import DatabaseManager
    from mineru.doclib.services import content_read_svc as svc
    load, loaded = svc.load_pages_from_done_batches, {}

    def load_once(data_dir, sha256, tier, rows, *, requested_page_numbers=None, image_sources_by_page=None):
        for_image = image_sources_by_page is not None
        key = (sha256, tier, for_image, json.dumps([dict(r) for r in rows], default=str))  # 重新解析过就是另一批
        if key not in loaded:
            sources = {} if for_image else None
            loaded[key] = load(data_dir, sha256, tier, rows, image_sources_by_page=sources), sources
        pages, sources = loaded[key]
        if for_image:
            image_sources_by_page.update(sources)
        return pages

    svc.load_pages_from_done_batches = load_once
    cfg = get_config()
    db = DatabaseManager(os.path.expanduser(cfg.doclib.sqlite.path), cfg.doclib.sqlite)
    return svc.ContentReadService(db, data_dir=cfg.doclib.data_dir, latex_delimiters=cfg.render.latex_delimiters)


def main():
    replies, sys.stdout = sys.stdout, sys.stderr  # 库里的 print 不能混进回复

    def reply(**message):
        replies.write(json.dumps(message, ensure_ascii=False) + "\n")
        replies.flush()

    library = open_library()
    reply(ok=True, text="ready")
    with asyncio.Runner() as runner:
        for line in sys.stdin:
            try:
                request = json.loads(line)
                if request["output"]:
                    content = runner.run(library.read_locator(request["locator"], format="image", image_format="png",
                                                              no_marker=True))
                    shutil.move(content.asset.path, request["output"])  # MinerU 先写在自己的临时目录里：移走，不留副本
                    reply(ok=True, text="")
                else:
                    content = runner.run(library.read_locator(request["locator"], no_marker=True))
                    reply(ok=True, text=content.content or "")
            except Exception as e:  # 任何失败都交回 doctrans，由它改用 mineru read 重做并取得正式的错误信息
                reply(ok=False, error=f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    main()

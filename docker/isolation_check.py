"""在 doctrans 容器里检查网络隔离（docs/container.md V5）：

    docker compose run --rm --entrypoint python doctrans /opt/check/isolation_check.py [--expect-ollama]

公网的域名解析和直连都必须失败；给了 --expect-ollama 时，ollama:11434 必须连得上。全部符合时退出码 0。
"""
import socket
import sys

PUBLIC = [("1.1.1.1", 443), ("8.8.8.8", 53), ("pypi.org", 443), ("mineru.net", 443)]


def reachable(host, port, timeout=5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def main():
    ok = True
    for host, port in PUBLIC:
        if reachable(host, port):
            print(f"✗ 连得上公网 {host}:{port}：网络没有隔离")
            ok = False
        else:
            print(f"✓ 连不上公网 {host}:{port}")
    if "--expect-ollama" in sys.argv:
        if reachable("ollama", 11434):
            print("✓ 连得上 ollama:11434")
        else:
            print("✗ 连不上 ollama:11434：Ollama 没启动，或不在 dt-internal 网络上")
            ok = False
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

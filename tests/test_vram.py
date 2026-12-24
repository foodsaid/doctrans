"""解析前释放 Ollama 里的翻译模型：只动本机、只动自己的模型，出错不影响解析。"""
import io
import json
import urllib.error

from doctrans import llm

URL = "http://localhost:11434/v1/chat/completions"


def ollama(monkeypatch, names):
    calls = []

    def urlopen(req, timeout):
        calls.append(req.full_url.rsplit("/", 1)[-1])
        if calls[-1] == "generate":
            assert json.loads(req.data) == {"model": "qwen4", "keep_alive": 0}   # 没有 prompt：只卸载，不生成
            names.remove("qwen4:latest")
        return io.BytesIO(json.dumps({"models": [{"name": n} for n in names]}).encode())

    monkeypatch.setattr(llm, "urlopen", urlopen)
    monkeypatch.setattr(llm, "_sleep", lambda s: None)
    return calls


def test_only_our_loaded_model_is_released(monkeypatch):
    calls = ollama(monkeypatch, ["qwen4:latest", "other:7b"])
    assert llm.release(URL, "qwen4") and calls == ["ps", "generate", "ps"]
    assert not llm.release(URL, "qwen4") and calls[3:] == ["ps"]                  # 没载入：不发请求，免得反而载入


def test_other_machines_and_other_services_are_left_alone(monkeypatch):
    calls = ollama(monkeypatch, ["qwen4:latest"])
    assert not llm.release("http://192.168.1.9:11434/v1/chat/completions", "qwen4") and calls == []

    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)
    monkeypatch.setattr(llm, "urlopen", refuse)
    assert not llm.release(URL, "qwen4")                                          # llama.cpp、vLLM 没有这个接口

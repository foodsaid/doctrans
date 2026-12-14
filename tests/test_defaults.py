"""全机默认配置 doctrans.toml：模型名、地址写一次，所有书共用。"""
import pytest

from doctrans import config, inspect_pdf, llm, setup_env
from .conftest import make_pdf


def book_config(tmp_path, llm_section=""):
    cfg = tmp_path / "configs" / "a.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f'input = "../inbox/a.pdf"\noutput = "../work/a"\n{llm_section}', encoding="utf-8")
    return cfg


def test_precedence_is_env_then_book_then_machine_defaults_then_code(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("DOCTRANS_HOME", str(home))
    assert config.load(book_config(tmp_path)).model == config.Config.model          # 没有默认文件：代码默认值
    (home / "doctrans.toml").write_text('[llm]\nmodel = "qwen4"\nparallel = 1\nurl = "http://192.168.1.5:11434/v1/chat/completions"\n',
                                        encoding="utf-8")
    cfg = config.load(book_config(tmp_path))
    assert (cfg.model, cfg.parallel, cfg.llm_url) == ("qwen4", 1, "http://192.168.1.5:11434/v1/chat/completions")
    assert config.machine().model == "qwen4"                                          # 环境检查、dt setup 也用它
    cfg = config.load(book_config(tmp_path, '[llm]\nmodel = "gemma4:12b"\n'))
    assert (cfg.model, cfg.parallel) == ("gemma4:12b", 1)                             # 书里写的只覆盖写了的字段
    monkeypatch.setenv("DOCTRANS_LLM_URL", "http://ollama:11434/v1/chat/completions")
    assert config.load(book_config(tmp_path)).llm_url == "http://ollama:11434/v1/chat/completions"


@pytest.mark.parametrize("text", ['pages = "1-5"\n', '[structure]\nheadings = "numbers"\n', '[llm]\nmodle = "qwen4"\n'])
def test_machine_defaults_reject_per_book_settings_and_typos(tmp_path, text):
    path = tmp_path / "doctrans.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(SystemExit, match="书的配置"):
        config.read_defaults(path)


def test_bad_values_in_machine_defaults_name_that_file(tmp_path):
    path = tmp_path / "doctrans.toml"
    path.write_text('[llm]\nurl = "localhost:11434"\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="doctrans.toml"):
        config.machine(path)


def test_ollama_model_without_tag_means_latest():
    names = ["qwen4:latest", "qwen3.8:27b", "bge-m3:latest", "qwen3-embedding:0.6b"]
    assert llm.has_model("qwen4", names) and llm.has_model("qwen3.8:27b", names)
    assert not llm.has_model("qwen3.8", names) and not llm.has_model("gemma4:12b", names)
    assert setup_env.pick_model("qwen4", names) == "qwen4"                         # 默认模型在服务上就用它
    assert config.Config(input=".", output=".").model == "qwen4"
    assert setup_env.pick_model("gemma4:12b", ["bge-m3:latest", "qwen4:latest"]) == "qwen4:latest"   # 跳过向量模型


def test_setup_writes_a_template_once_listing_the_chat_models(tmp_path):
    path = tmp_path / "doctrans.toml"
    names = ["coai-embed:latest", "qwen4:latest", "qwen3.8:27b"]
    assert setup_env.write_defaults(path, config.Config(input=tmp_path, output=tmp_path), lambda url, key=None, allow_remote=False: (url, names))
    text = path.read_text(encoding="utf-8")
    assert 'model = "qwen4"' in text and "qwen4:latest、qwen3.8:27b" in text and "coai-embed" not in text
    assert config.machine(path).model == "qwen4"                                # 模板本身能被读进来
    path.write_text('[llm]\nmodel = "qwen4"\n', encoding="utf-8")
    assert not setup_env.write_defaults(path, config.machine(path), lambda url, key=None, allow_remote=False: (url, names))
    assert path.read_text(encoding="utf-8") == '[llm]\nmodel = "qwen4"\n'            # 已有的不动


def test_setup_template_is_written_even_when_the_model_server_is_down(tmp_path):
    def down(url, key=None):
        raise OSError("refused")
    path = tmp_path / "doctrans.toml"
    setup_env.write_defaults(path, config.Config(input=tmp_path, output=tmp_path), down)
    assert config.machine(path).model == config.Config.model and "没连上模型服务" in path.read_text(encoding="utf-8")


def test_setup_lists_books_that_pin_a_different_model(tmp_path):
    configs = tmp_path / "configs"
    book_config(tmp_path, '[llm]\nmodel = "qwen3.8:27b"\n')
    (configs / "b.toml").write_text('input = "x.pdf"\noutput = "w"\n[llm]\nmodel = "qwen4"\n', encoding="utf-8")
    (configs / "c.toml").write_text('input = "x.pdf"\noutput = "w"\n', encoding="utf-8")
    (configs / "broken.toml").write_text("[llm\n", encoding="utf-8")
    assert setup_env.pinned_books(configs, "qwen4") == [("a.toml", "qwen3.8:27b")]


def test_new_book_configs_follow_the_machine_defaults(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "doctrans.toml").write_text('[llm]\nmodel = "qwen4"\n', encoding="utf-8")
    monkeypatch.setenv("DOCTRANS_HOME", str(home))
    pdf = tmp_path / "inbox" / "book.pdf"
    pdf.parent.mkdir()
    make_pdf(pdf)
    path = inspect_pdf.inspect(pdf, tmp_path / "configs")
    assert config.load(path).model == "qwen4"

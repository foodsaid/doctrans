"""人名统一译法和引号规范：用合成小说段落，不依赖真实书。"""
import json

from doctrans import config, names, qa, translate

from .conftest import fake_ask_json

NOVEL = [
    "It is a truth universally acknowledged that Mr. Darcy was proud. Elizabeth laughed at him.",
    "“You are too hasty,” said Elizabeth to Jane, and Mr. Darcy looked at Lady Catherine.",
    "Well, Jane thought, Elizabeth would never marry Mr. Darcy while Lady Catherine lived at Rosings.",
    "The ball at Netherfield was over. Jane and Elizabeth walked home with Mr. Bingley.",
    "When Mr. Darcy came to Longbourn, Elizabeth and Jane were in the garden near Rosings.",
    "Lady Catherine wrote to Elizabeth, and Mr. Bingley went back to Netherfield with Jane.",
    "Well, well, the evening was well spent; the ball was good.",
    "Later Mr. Darcy bowed, Mr. Bingley smiled, and both rode from Netherfield to Rosings.",
]


def test_recurring_capitalised_names_are_collected_and_sentence_starts_are_not():
    found = names.candidates(NOVEL, "English", min_count=3)
    assert {"Elizabeth", "Jane", "Mr. Darcy", "Lady Catherine", "Mr. Bingley", "Rosings", "Netherfield"} <= set(found)
    assert not {"Well", "The", "When", "It", "Darcy", "Catherine"} & set(found)   # 句首词、只在称谓里出现的部分
    assert names.candidates(["Die Tür war zu. Gregor sah die Tür."] * 5, "German") == []   # 德语名词都大写：不做
    war = ["So said Sun Tzŭ, and Ts’ao Ts’ao agreed; see Figure 3 and Section IV. Cf. infra, Fig. 2. ![Image](x.png)",
           "The sun rose. Cf. Ts’ao Ts’ao on this."] * 6                      # 小写的 sun 不影响 Sun Tzŭ
    found = names.candidates(war, "English")
    assert "Sun Tzŭ" in found and "Ts’ao Ts’ao" in found                  # 威妥玛拼音：带 ŭ 和撇号
    assert not {"Figure", "Section", "Cf", "Fig", "Image", "Sun", "Ts"} & set(found)


def names_model(seen):
    def model(url, model, system, user, timeout=900, **kw):
        seen.append(system)
        if "proper names" in system:
            table = {"Elizabeth": "伊丽莎白", "Jane": "简", "Mr. Darcy": "达西先生", "Lady Catherine": "凯瑟琳夫人"}
            return [{"i": x["i"], "zh": table.get(x["src"], "名" + x["src"])} for x in json.loads(user)]
        return fake_ask_json(url, model, system, user)
    return model


def test_names_are_translated_once_saved_with_the_book_and_sent_with_each_batch(book, monkeypatch):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    cfg.source_lang, cfg.batch = "English", 2
    seen = []
    monkeypatch.setattr(translate, "ask_json", names_model(seen))
    translate.translate(cfg, NOVEL, [], lambda m: None)
    assert sum("proper names" in s for s in seen) == 1
    saved = dict(translate.load_glossary([cfg.output / "names.csv"]))
    assert saved["Elizabeth"] == "伊丽莎白" and saved["Mr. Darcy"] == "达西先生"
    batch = next(s for s in seen if "proper names" not in s and "Elizabeth" in s)
    assert "Elizabeth = 伊丽莎白" in batch
    # 人名不计入术语摘要：已有缓存不会因为多了人名表而重译
    rec = json.loads((cfg.output / "translate_cache.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert rec["g"] == translate.terms_key(NOVEL[0], [])
    # 人名表手改过：下次照用，不再问模型
    (cfg.output / "names.csv").write_text("source,target\nElizabeth,伊莉莎白\n", encoding="utf-8")
    seen.clear()
    translate.translate(cfg, NOVEL + ["Elizabeth smiled at the new day in the garden."], [], lambda m: None)
    assert not any("proper names" in s for s in seen)
    assert any("Elizabeth = 伊莉莎白" in s for s in seen)


def test_dialogue_quotes_are_normalised_but_ui_labels_are_kept():
    src = '"You are too hasty," said Elizabeth. Click "File > Save" to keep it.'
    zh = "「你太草率了，」伊丽莎白说。点击「文件 > 保存」保存。"
    assert translate.normalize_quotes(src, zh) == "“你太草率了，”伊丽莎白说。点击「文件 > 保存」保存。"
    assert translate.normalize_quotes(src, '他说："我们走吧。" 然后<img alt="a">离开。') == "他说：“我们走吧。” 然后<img alt=\"a\">离开。"
    assert translate.normalize_quotes("「既に」 is Japanese.", "「既に」是日语。") == "「既に」是日语。"   # 原文就有「」：不动
    nested = translate.normalize_quotes('"He said \'go\' twice," she wrote.', "「他说『走』两遍，」她写道。")
    assert nested == "“他说‘走’两遍，”她写道。"


def test_qa_reports_names_rendered_inconsistently(tmp_path):
    blocks = ["Elizabeth went out."] * 6
    zh = ["伊丽莎白出去了。"] * 2 + ["伊莉莎白出去了。"] * 4
    assert qa.glossary_misses(blocks, zh, [("Elizabeth", "伊丽莎白")]) == [("Elizabeth", "伊丽莎白", 6, 2)]


def test_model_control_tokens_and_json_fragments_count_as_model_meta():
    """小模型偶尔把 JSON 收尾、思考通道标记和对提示词的议论写进译文：当作混入推理，重试或逐段；缓存里的下次重译。"""
    src = "“I had much rather go in the coach.”"
    for bad in ["“我倒宁愿坐马车去。”}]`]`} <|thought|>```json [{", "“责怪你！噢，不。”}]`]`} <br> (Note: The prompt asks for a JSON array",
                "“好。”<channel|>```json"]:
        assert translate.has_model_meta(src, bad), bad
    assert not translate.has_model_meta(src, "“我倒宁愿坐马车去。”")
    assert not translate.has_model_meta("Use ```json fences and <|endoftext|> tokens.", "使用 ```json 围栏和 <|endoftext|> 标记。")


def test_qa_sample_pages_stay_inside_short_pdfs():
    """只有一页的成品（很短的文档）不能去抽第 2 页。"""
    assert qa.sample_pages(1) == [0]
    assert qa.sample_pages(2) == [0, 1]
    assert qa.sample_pages(70) == [1, 10, 20, 30, 40, 50, 60]


def test_words_that_only_open_paragraphs_after_headings_or_page_markers_are_not_names():
    """段首的普通词（「Small rivers …」）前面是标题行或页码标记时也算句首，不当成专名；真正的人名照样认出。"""
    para = ("Small rivers shape the land. Engineers say so. Records agree with Tom Ashford, "
            "who measured them with Tom Ashford's own tools.")
    blocks = []
    for k in range(6):
        blocks += [f"<!-- page {k + 1} of 6 -->", f"## Chapter {k + 1}", para, "Engineers who design bridges listen to Tom Ashford."]
    assert names.candidates(blocks, "English") == ["Tom Ashford"]


def test_title_case_lines_do_not_make_common_words_look_like_names():
    """封面上的书名「Rivers, Bridges and Records」里的 Records 不算句中出现。"""
    para = "Records kept by millers are useful. Engineers read them with Anna Weber, who keeps them for Anna Weber's town."
    blocks = ["Rivers, Bridges and Records", "A Field Guide"] + [para] * 6
    assert names.candidates(blocks, "English") == ["Anna Weber"]
    assert names.title_like("Rivers, Bridges and Records") and not names.title_like("Tom Ashford measured the river.")


def test_place_names_keep_capitalised_words_inside_and_languages_are_not_names():
    """「New York」「Great Britain」句中出现时整个是专名，不能剥成「York」；Greek、French 这类语言、
    国籍词在不同上下文里是「希腊语」「希腊人」「希腊的」，不统一成一个译法。"""
    text = ["He sailed from New York to Great Britain, reading Greek and French poets.",
            "a new house, a new coat, new snow and great trees; the new moon was great.",   # new、great 平时小写
            "In New York the Greek scholars met; Great Britain sent French wine to Concord."] * 4
    found = names.candidates(text, "English", min_count=3)
    assert {"New York", "Great Britain", "Concord"} <= set(found)
    assert not {"York", "Britain", "Greek", "French"} & set(found)


def test_trademarks_keep_their_original_form_and_adjectives_from_the_model_are_dropped(tmp_path):
    """带 ™/® 的名称（「Project Gutenberg™」）照原文写、不请模型译，包含它的长词组不单列；
    模型把某个词译成「…的」「…语」的，说明它不是专名，不进专名表。"""
    cfg = config.Config(input=tmp_path / "a.pdf", output=tmp_path)
    cfg.source_lang = "English"
    text = ["Read the Project Gutenberg™ License at Concord; Project Gutenberg™ is free. Thoreau lived in Concord.",
            "Under the Project Gutenberg License, Thoreau and Emerson walked to Concord with Emerson."] * 5
    asked = []

    def ask(system, user, count):
        items = json.loads(user)
        asked.extend(x["src"] for x in items)
        table = {"Thoreau": "梭罗", "Emerson": "爱默生", "Concord": "康科德", "Under": "在…之下的"}
        return [{"i": x["i"], "zh": table.get(x["src"], "某某的")} for x in items]

    entries = dict(names.load_or_build(cfg, text, [], ask, lambda m: None))
    assert entries["Project Gutenberg"] == "Project Gutenberg"
    assert "Project Gutenberg" not in asked and "Project Gutenberg License" not in entries
    assert entries["Thoreau"] == "梭罗" and entries["Concord"] == "康科德"
    assert not any(t.endswith(("的", "语")) for t in entries.values())


def test_technical_books_list_items_bold_ui_labels_and_product_names():
    """技术书：列表项、表格单元格开头的「Furthermore」「We’ve」是句首；加粗的界面名称（click **Finish**）不算专名；
    「SAP Gateway」整个是产品名，不剩下「Gateway」让模型译成「网关」。"""
    blocks = []
    for i in range(6):
        blocks += [f"- Furthermore, the service number {i} is registered.",
                   f"| We’ve also | added row {i} |",
                   f"In the wizard, click **Finish** to create table {i}.",
                   f"The request goes through SAP Gateway and then reaches SAP Web IDE in step {i}."]
    found = names.candidates(blocks, "English")
    assert "Furthermore" not in found and "We’ve" not in found and "Finish" not in found
    assert "SAP Gateway" in found and "Gateway" not in found


def test_kept_quotations_in_another_language_are_listed_apart_from_missed_translations():
    """英文书里保留原文的拉丁文、法文诗句是引文，不是漏译；作者自己写的英文诗句没译才是漏译。"""
    latin = "“Nec bella fuerunt,\nFaginus astabat dum scyphus ante dapes.”"
    latin2 = "“Erret, et extremos alter scrutetur Iberos.\nPlus habet hic vitæ, plus habet ille viæ.”"
    french = "« Je ne sais quoi de plus doux que la vie au bord du lac, quand le soleil se couche sur les eaux. »"
    english = "“Nor wars did men molest,\nWhen only beechen bowls were in request.”"
    for text in (latin, latin2, french):
        assert qa.other_language(text, "English"), text
    assert not qa.other_language(english, "English")
    for text in ["Electricity, 76 Electrodynamics, 13, 19, 41, 44, 76 Electron, 21, 22 Ellipse, 54",   # 索引
                 "Kipling (Rudyard). BARRACK-ROOM BALLADS. 第 205,000 册。Cr. 8vo. Buckram, gilt top.",  # 半译
                 "<table><tr><td><em>Ruskin</em></td><td>Modern Painters</td><td>Sesame and Lilies</td></tr></table>"]:
        assert not qa.other_language(text, "English"), text
    assert not qa.other_language(latin, "Latin") and not qa.other_language(latin, "Japanese")   # 只认英文、德文原书
    assert qa.other_language("Sed ut perspiciatis unde omnis iste natus error sit voluptatem accusantium.", "German")
    assert not qa.other_language("Als Gregor Samsa eines Morgens aus unruhigen Träumen erwachte, fand er sich.", "German")


def test_qa_skips_real_code_and_ui_label_lists():
    """技术书：被解析成一整行的代码块不算「代码块里的正文」；界面名称清单（列表项或整行加粗）不算疑似漏译。"""
    from doctrans.preflight import prose_in_code
    code = "```\nclass Vehicle {   private brand: string;   private color: string;   constructor(pBrand: string) { this.brand = pBrand; } }\n```"
    prose = "```\nThis is the part of the guide that you should read before you install the tools on the machine.\n```"
    assert prose_in_code([code]) == [] and len(prose_in_code([prose])) == 1
    labels = "- Application modeler\n- Service modeler\n- Guided development"
    bold = "**OData V2 – UI**\n**OData V2 – WebAPI**\n**OData V4 – UI**"
    sentence = "You can open the service binding and publish it, which makes the service available to every client."
    assert qa.untranslated([labels, bold, sentence], [labels, bold, sentence]) == [sentence]

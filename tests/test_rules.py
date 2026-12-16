"""Tests for content rules, keyword filters and caption templates."""
from __future__ import annotations

from app.core import rules
from app.core.rules import (
    RuleConfig,
    RuleResolver,
    apply_caption,
    classify_media,
    evaluate,
    keywords_match,
    media_meta,
)


class _A:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _msg(**kw):
    return _A(**kw)


def test_classify_types():
    assert classify_media(_msg(video=_A())) == rules.TYPE_VIDEO
    assert classify_media(_msg(video_note=_A())) == rules.TYPE_VIDEO_NOTE
    assert classify_media(_msg(gif=_A())) == rules.TYPE_ANIMATION
    assert classify_media(_msg(photo=_A())) == rules.TYPE_PHOTO
    assert classify_media(_msg(document=_A(mime_type="video/mp4"))) == rules.TYPE_VIDEO
    assert classify_media(_msg(document=_A(mime_type="application/pdf"))) == rules.TYPE_DOCUMENT
    assert classify_media(_msg()) == rules.TYPE_OTHER


def test_media_meta():
    m = _msg(video=_A(duration=90, size=1000, w=1920, h=1080))
    meta = media_meta(m)
    assert meta["duration"] == 90
    assert meta["size"] == 1000
    assert rules.resolution(meta) == 1920


def test_evaluate_duration_and_keywords():
    cfg = RuleConfig(allow_video=True, min_duration=30, max_duration=600,
                     exclude_keywords="спам,реклама")
    ok, reason = evaluate(cfg, rules.TYPE_VIDEO, {"duration": 10, "size": 100}, "")
    assert ok is False and "длительность" in reason
    ok, reason = evaluate(cfg, rules.TYPE_VIDEO, {"duration": 100, "size": 100},
                          "видео про котиков спам")
    assert ok is False and "exclude" in reason
    ok, reason = evaluate(cfg, rules.TYPE_VIDEO, {"duration": 100, "size": 100},
                          "нормальное видео")
    assert ok is True


def test_keywords_modes():
    assert keywords_match("a b c", ["a", "x"], "any") is True
    assert keywords_match("a b c", ["a", "b"], "all") is True
    assert keywords_match("a b c", ["a", "z"], "all") is False
    assert keywords_match("это фраза", ["фраза"], "phrase") is True
    assert keywords_match("abc123", [r"\d+"], "regex") is True


def test_caption_modes():
    vars_ = {"source_title": "Chan", "date": "2026"}
    assert apply_caption(RuleConfig(caption_mode="keep"), "orig", vars_) == "orig"
    assert apply_caption(RuleConfig(caption_mode="remove"), "orig", vars_) == ""
    assert apply_caption(RuleConfig(caption_mode="replace",
                                    caption_template="{source_title} {date}"),
                         "orig", vars_) == "Chan 2026"
    pre = apply_caption(RuleConfig(caption_mode="prepend",
                                   caption_template="{source_title}"), "orig", vars_)
    assert pre == "Chan\norig"


def test_global_config_roundtrip_keyword_and_mode(db):
    """D7 regression: PUT /api/rules/global wrote keyword/caption settings,
    but global_config() only read _TYPE_COLS/_NUM_COLS, so saved global
    keywords silently vanished on reload and never reached the pipeline."""
    db.set_setting("rule.include_keywords", "проверка")
    db.set_setting("rule.exclude_keywords", "спам")
    db.set_setting("rule.keyword_mode", "phrase")
    db.set_setting("rule.caption_mode", "prepend")
    db.set_setting("rule.caption_template", "{source_title} {date}")
    db.set_setting("rule.min_duration", "45")
    cfg = RuleResolver(db.conn).global_config()
    assert cfg.include_keywords == "проверка"
    assert cfg.exclude_keywords == "спам"
    assert cfg.keyword_mode == "phrase"
    assert cfg.caption_mode == "prepend"
    assert cfg.caption_template == "{source_title} {date}"
    assert cfg.min_duration == 45
    # effective config of an unassigned source inherits the global keywords
    eff = RuleResolver(db.conn).effective(777, None)
    assert eff.include_keywords == "проверка"


def test_effective_resolution_source_over_category(db):
    db.create_category("C1", topic_id=1, min_seconds=30)
    cat_id = db.list_categories()[0]["id"]
    db.set_assignment(501, cat_id)
    res = RuleResolver(db.conn)
    # source min_duration overrides category default
    res.save_source_rules(501, {"min_duration": 120})
    cfg = res.effective(501, cat_id)
    assert cfg.min_duration == 120
    # category default applies when no source override
    res.save_source_rules(502, {"min_duration": None})
    db.set_assignment(502, cat_id)
    cfg2 = res.effective(502, cat_id)
    assert cfg2.min_duration == 30


def test_global_config_reads_string_fields(db):
    """QA 3.5.1: global keyword/caption rules must survive a settings roundtrip."""
    res = RuleResolver(db.conn)
    db.set_setting("rule.include_keywords", "кот, котик")
    db.set_setting("rule.exclude_keywords", "спам")
    db.set_setting("rule.keyword_mode", "all")
    db.set_setting("rule.caption_mode", "prepend")
    db.set_setting("rule.caption_template", "{source_title} / {date}")
    cfg = res.global_config()
    assert cfg.include_keywords == "кот, котик"
    assert cfg.exclude_keywords == "спам"
    assert cfg.keyword_mode == "all"
    assert cfg.caption_mode == "prepend"
    assert cfg.caption_template == "{source_title} / {date}"


def test_global_config_empty_values_are_none(db):
    res = RuleResolver(db.conn)
    db.set_setting("rule.include_keywords", "")
    db.set_setting("rule.caption_template", "null")
    cfg = res.global_config()
    assert cfg.include_keywords is None
    assert cfg.caption_template is None
    # modes keep their defaults when stored empty
    assert cfg.keyword_mode == rules.KEYWORD_ANY
    assert cfg.caption_mode == rules.CAP_KEEP


def test_effective_applies_global_keywords(db):
    res = RuleResolver(db.conn)
    db.set_setting("rule.include_keywords", "рецензия")
    ok, _ = res.evaluate_message(_msg(video=_A(), text="новая рецензия на фильм"),
                                 source_id=900, category_id=None,
                                 media_type=rules.TYPE_VIDEO)
    assert ok is True
    ok, reason = res.evaluate_message(_msg(video=_A(), text="просто видео"),
                                      source_id=900, category_id=None,
                                      media_type=rules.TYPE_VIDEO)
    assert ok is False and "ключевые слова" in reason


# ---------------------------------------------------------------------------
# FR-07 (product-completion): link-vs-text classification, ext/MIME filters,
# exclude keyword_mode.
# ---------------------------------------------------------------------------

class _LinkMsg:
    video = None; gif = False; video_note = None; photo = None; document = None
    text = "Смотрите https://example.com/post"
    entities = []


class _PlainMsg:
    video = None; gif = False; video_note = None; photo = None; document = None
    text = "просто текст без ссылки"
    entities = []


class _EntityLink:
    def __init__(self):
        self.url = "https://t.me/durov/1"


class _EntityMsg:
    video = None; gif = False; video_note = None; photo = None; document = None
    text = "клик"
    entities = [_EntityLink()]


def test_classify_media_link_vs_text():
    assert rules.classify_media(_LinkMsg()) == "link"
    assert rules.classify_media(_PlainMsg()) == "other"
    assert rules.classify_media(_EntityMsg()) == "link"


def test_evaluate_link_gate_tristate():
    # allow_link unset (None) -> follows allow_text (legacy behaviour)
    cfg = RuleConfig(allow_text=False)
    ok, why = rules.evaluate(cfg, "link", {}, "x")
    assert ok is False and "link" in why
    cfg.allow_text = True
    assert rules.evaluate(cfg, "link", {}, "x")[0] is True
    # explicit allow_link=0 overrides allow_text=1
    cfg.allow_link = False
    assert rules.evaluate(cfg, "link", {}, "x")[0] is False
    # explicit allow_link=1 overrides allow_text=0
    cfg = RuleConfig(allow_text=False, allow_link=True)
    assert rules.evaluate(cfg, "link", {}, "x")[0] is True


class _Doc:
    file_name = "archive.zip"; mime_type = "application/zip"; size = 10
    duration = 0; w = None; h = None


class _DocMsg:
    video = None; gif = False; video_note = None; photo = None
    document = _Doc(); text = ""
    entities = []


def test_document_ext_and_mime_filters():
    meta = rules.media_meta(_DocMsg())
    assert meta["file_name"] == "archive.zip" and meta["mime"] == "application/zip"
    # inactive filters -> allowed
    cfg = RuleConfig(allow_document=True)
    assert rules.evaluate(cfg, "document", meta, "")[0] is True
    # extension match / mismatch
    cfg.file_exts = "zip, rar"
    assert rules.evaluate(cfg, "document", meta, "")[0] is True
    cfg.file_exts = "mp4, mkv"
    ok, why = rules.evaluate(cfg, "document", meta, "")
    assert ok is False and "расширение" in why
    # MIME exact + wildcard
    cfg.file_exts = None
    cfg.file_mimes = "video/mp4"
    assert rules.evaluate(cfg, "document", meta, "")[0] is False
    cfg.file_mimes = "application/*"
    assert rules.evaluate(cfg, "document", meta, "")[0] is True
    cfg.file_mimes = "image/*"
    assert rules.evaluate(cfg, "document", meta, "")[0] is False


def test_exclude_keywords_honour_keyword_mode():
    # phrase mode: "красная шапка" matches only the full phrase
    cfg = RuleConfig(allow_text=True, exclude_keywords="красная шапка",
                     keyword_mode="phrase")
    assert rules.evaluate(cfg, "other", {}, "красная")[0] is True
    assert rules.evaluate(cfg, "other", {}, "красная шапка тут")[0] is False
    # regex mode
    cfg = RuleConfig(allow_text=True, exclude_keywords=r"spam\d+",
                     keyword_mode="regex")
    assert rules.evaluate(cfg, "other", {}, "spam42")[0] is False
    assert rules.evaluate(cfg, "other", {}, "spamhere")[0] is True


def test_topic_policy_roundtrip_new_fields(db):
    from app.core import topics as topics_mod
    d = {"allow_text": 0, "allow_link": 1, "file_exts": "mp4,mkv",
         "file_mimes": "video/*"}
    p = topics_mod.policy_from_dict(d)
    assert p.allow_link is True and p.file_exts == "mp4,mkv"
    flat = topics_mod.policy_to_dict(p)
    assert flat["allow_link"] == 1 and flat["file_exts"] == "mp4,mkv"
    # all new fields are in POLICY_FIELDS (topics persistence contract)
    for k in ("allow_link", "file_exts", "file_mimes"):
        assert k in topics_mod.POLICY_FIELDS

"""wa_core.live: the Python port of extension/src/live_core.js, checked against the shared fixture."""
import json

import pytest

from wa_core import live, shared_data
from wa_core.config import Config

CASES = json.loads((__import__("pathlib").Path(__file__).parent / "fixtures" / "live_cases.json")
                   .read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES["locate"], ids=lambda c: c["name"])
def test_locate(case):
    text = case["block"]
    got = live.locate_all(text, case["issues"])
    expect = []
    for e in case["expect"]:
        start = len(e["prefix"])  # the fixture gives spans as text; Python offsets are code points
        expect.append((start, start + len(e["match"])))
        assert text[start:start + len(e["match"])] == e["match"]
    assert [(i["start"], i["end"]) for i in got] == expect


@pytest.mark.parametrize("case", CASES["split"], ids=lambda c: c["name"])
def test_split(case):
    text = case["text"]
    got = [{"prefix": text[:b.start], "text": b.text, "skip": bool(b.skip)} for b in live.split_blocks(text)]
    assert got == case["expect"]


def test_split_long_paragraph_into_sentence_chunks():
    s = CASES["split_long"]
    text = s["sentence"] * s["count"]
    blocks = live.split_blocks(text, s["max"])
    assert len(blocks) == s["expect_chunks"]
    assert [len(b.text) for b in blocks] == s["expect_chunk_lengths"]
    assert "".join(b.text for b in blocks) == text
    assert blocks[1].start == 600


def test_split_single_overlong_sentence_is_skipped():
    blocks = live.split_blocks("word " * 200, 600)
    assert len(blocks) == 1 and blocks[0].skip == "too_long"


def test_split_offsets_are_code_points_with_emoji():
    text = "😀 first line here\n\nשלום עולם, מה שלומך היום?"
    blocks = live.split_blocks(text)
    assert [text[b.start:b.end] for b in blocks] == [b.text for b in blocks]
    assert blocks[1].start == len("😀 first line here\n\n")


@pytest.mark.parametrize("case", CASES["carry"], ids=lambda c: c["name"])
def test_carry(case):
    got = live.carry_over(case["old"], [{"start": a, "end": b} for a, b in case["issues"]], case["new"])
    assert [[i["start"], i["end"]] for i in got] == case["expect"]


def test_lru_evicts_oldest():
    c = live.LruCache(2)
    c.set("a", 1); c.set("b", 2); c.get("a"); c.set("c", 3)
    assert c.has("a") and c.has("c") and not c.has("b")


def test_plan_request_skips_cached_and_skipped_and_respects_caps():
    blocks = [live.Block(0, 0, t, live.skip_reason(t))
              for t in ["one two three", "cached block here", "x", "four five six", "seven eight nine"]]
    plan = live.plan_request(blocks, lambda t: t == "cached block here",
                             {"max_blocks_per_request": 2, "max_chars_per_request": 3000})
    assert plan == [{"id": 1, "text": "one two three"}, {"id": 2, "text": "four five six"}]
    tiny = live.plan_request(blocks, lambda t: False, {"max_blocks_per_request": 6, "max_chars_per_request": 20})
    assert tiny == [{"id": 1, "text": "one two three"}]


def test_rate_window():
    w = live.RateWindow(2, 60)
    assert w.allow(0) and w.allow(1) and not w.allow(2)
    assert w.allow(61)


def test_skip_reasons():
    assert live.skip_reason("hi") == "short"
    assert live.skip_reason("oneverylongword") == "short"
    assert live.skip_reason("12345 67890") == "no_letters"
    assert live.skip_reason('see <block id="1"> here') == "markup"
    assert live.skip_reason("a real sentence") is None


def test_utf16_offsets():
    s = "😀 I wnat"
    i = s.index("wnat")
    assert live.utf16_offset(s, i) == i + 1
    assert live.utf16_to_index(s, live.utf16_offset(s, i)) == i
    assert live.utf16_offset("שלום", 2) == 2


def test_cache_key_depends_on_language_and_style():
    a = live.cache_key(Config(), "text")
    assert a != live.cache_key(Config(live_style=False), "text")
    assert a != live.cache_key(Config(explanation_language="he"), "text")


# ---------------------------------------------------------------- request and response
BLOCKS = [{"id": 1, "text": "I wnat to go."}, {"id": 2, "text": "Its fine, thank you."}]


def test_request_uses_fast_model_and_disables_thinking_for_haiku():
    cfg = Config(api_key="k", model="claude-opus-5-5")
    req = live.build_live_request(BLOCKS, cfg)
    spec = shared_data.live()
    assert req["model"] == "claude-haiku-5-5" == cfg.fast_model
    assert req["thinking"] == {"type": "disabled"}
    assert req["max_tokens"] == spec["max_tokens"] == 2000
    assert req["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": spec["schema"]}}
    for k in ("fallbacks", "betas", "temperature", "top_p", "top_k"):
        assert k not in req
    assert req["messages"] == [{"role": "user", "content":
                                '<block id="1">I wnat to go.</block>\n<block id="2">Its fine, thank you.</block>'}]
    assert spec["style_instruction"]["on"] in req["system"]
    assert "at most " + str(spec["limits"]["max_issues_per_block"]) + " issues per block" in req["system"].lower()


def test_request_custom_model_keeps_thinking_default():
    req = live.build_live_request(BLOCKS, Config(fast_model="claude-sonnet-5-5"))
    assert req["model"] == "claude-sonnet-5-5" and "thinking" not in req


def test_request_style_off_and_language():
    req = live.build_live_request(BLOCKS, Config(live_style=False, explanation_language="he"))
    spec = shared_data.live()
    assert spec["style_instruction"]["off"] in req["system"]
    assert "written in Hebrew" in req["system"]
    for ph in ("{style_instruction}", "{explanation_language}", "{max_issues}"):
        assert ph not in req["system"]


def test_parse_keeps_only_valid_issues():
    good = {"block": 1, "before": "I ", "original": "wnat", "replacement": "want", "type": "spelling",
            "explanation": "Typo."}
    raw = json.dumps({"issues": [
        good,
        {**good, "type": "nonsense"},
        {**good, "original": ""},
        {**good, "block": "1"},
        {**good, "block": True},
        {k: v for k, v in good.items() if k != "before"},
        "not an issue",
        {**good, "extra": 1},
    ]})
    got = live.parse_live_response(raw)
    assert got == [good, good]


@pytest.mark.parametrize("raw", ["not json", "[]", '{"issues": 3}', "", None, '{"nope": []}'])
def test_parse_bad_json_gives_empty(raw):
    assert live.parse_live_response(raw) == []


def test_locate_results_maps_block_ids():
    issues = [{"block": 1, "before": "I ", "original": "wnat", "replacement": "want", "type": "spelling", "explanation": ""},
              {"block": 2, "before": "", "original": "Its", "replacement": "It's", "type": "grammar", "explanation": ""},
              {"block": 3, "before": "", "original": "x", "replacement": "y", "type": "grammar", "explanation": ""}]
    got = live.locate_results(BLOCKS, issues)
    assert [(i["start"], i["end"]) for i in got[1]] == [(2, 6)]
    assert [(i["start"], i["end"]) for i in got[2]] == [(0, 3)]
    assert set(got) == {1, 2}

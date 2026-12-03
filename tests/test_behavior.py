import json
import random

import pytest

from voxkin.behavior import BehaviorFrame, BehaviorParser, behavior_prompt, registry_snapshot
from voxkin.text import SpokenTextFilter


def parse(parts, **options):
    parser = BehaviorParser("voice-17", **options)
    events = [event for part in parts for event in parser.feed(part)]
    events.extend(parser.finish())
    return events


def timeline(events):
    merged = []
    for item in events:
        if isinstance(item, str) and merged and isinstance(merged[-1], str):
            merged[-1] += item
        else:
            merged.append(item)
    return merged


def test_registry_is_the_execution_prompt_and_ui_dictionary():
    registry = registry_snapshot()
    assert json.loads(json.dumps(registry)) == registry
    assert registry["version"] == 1
    for key, row in registry["behaviors"].items():
        assert f"[{key}]{row['label']}" in behavior_prompt()
        frame, = parse([f"[{key}]"])
        assert frame.seq == 1 and frame.valid and frame.turn_id == "voice-17"
        result = frame.to_dict()
        for ref, table in (("emotion", "emotions"), ("expression", "expressions"), ("motion", "motions")):
            assert result[ref] == row[ref] and row[ref] in registry[table]
        assert result["prosody"] == registry["prosodies"][row["prosody"]]
        assert result["interruptible"] and result["priority"] > 0
    registry["behaviors"]["B03"]["motion"] = "mine_collect"
    assert parse(["[B03]"])[0].to_dict()["motion"] == "slow_nod"


def test_headers_arrive_before_text_and_plain_words_without_head_do_not_wait():
    parser = BehaviorParser("t")
    assert parser.feed("你好。") == ["你好。"]
    assert parser.feed("[B0") == []
    frame, = parser.feed("3]")
    assert frame.valid and frame.behavior_id == "B03"
    frames = parser.feed("慢慢来。[H8,N][B03:0]再试。")
    assert frames[0] == "慢慢来。" and frames[-1] == "再试。"
    assert frames[1].behavior_id == "B05" and frames[1].intensity == 8
    assert frames[2].seq == 3 and frames[2].prosody["speed"] == 1


@pytest.mark.parametrize("header, reason", [
    ("[B99]", "unknown_opcode"), ("[B03:10]", "invalid_parameter"), ("[B03:-1]", "invalid_parameter"),
    ("[B03:00]", "invalid_parameter"), ("[H10,N]", "invalid_parameter"),
    ("[B03,N]", "conflict"), ("[H8,T]", "conflict"),
    ("[B03,goto,12]", "conflict"), ("[B03;goto]", "invalid_syntax"),
])
def test_invalid_opcode_or_arguments_fall_back_to_neutral(header, reason):
    frame, text = timeline(parse(list(header + "继续。")))
    assert frame.behavior_id == "B00" and not frame.valid and frame.reason == reason
    assert text == "继续。"


def test_incremental_lexing_matches_whole_message_at_every_split():
    text = ("[B03]试试[地图](https://example.org/a([B04]))和[攻略]。"
            "`[B06]`、```json\n[B05]\n```、<action>[B02]</action>，"
            "[B99][H8,N]好了。[B0")
    expected = timeline(parse([text]))
    assert [e.behavior_id for e in expected if isinstance(e, BehaviorFrame)] == ["B03", "B00", "B05", "B00"]
    for i in range(len(text) + 1):
        assert timeline(parse([text[:i], text[i:]])) == expected
    assert timeline(parse(list(text))) == expected
    rng = random.Random(12)
    for _ in range(32):
        cuts = sorted(rng.sample(range(len(text) + 1), 10))
        positions = [0, *cuts, len(text)]
        assert timeline(parse([text[a:b] for a, b in zip(positions, positions[1:])])) == expected


def test_ordinary_brackets_links_punctuation_and_escaped_examples_survive():
    text = r"参考[S3]、[Build](url) 和 \[B03]。价格 [100]！"
    assert timeline(parse(list(text))) == [text]


def test_sequence_rejects_gaps_and_replays_but_can_recover_expected_number():
    frames = parse(["[B01@1][B03@1][B03@4][B04@2]"])
    assert [f.seq for f in frames] == [1, 2, 3, 4]
    assert [f.reason for f in frames] == ["", "old_sequence", "sequence_gap", ""]
    assert frames[-1].behavior_id == "B04"


def test_repeated_behavior_uses_only_registered_variants_and_replays_identically():
    registry = registry_snapshot()
    row = registry["behaviors"]["B03"]
    expected = [row["motion"], row["alternate_motion"], row["motion"]]
    assert all(motion in registry["motions"] for motion in expected)
    for _ in range(2):
        assert [f.to_dict()["motion"] for f in parse(["[B03]" * 3])] == expected


def test_truncated_header_and_nested_open_recover_before_next_sentence():
    frames = parse(["[B03:7[B06]", "走吧。", "[B0"])
    assert [(f.valid, f.reason) for f in frames if isinstance(f, BehaviorFrame)] == [
        (False, "truncated"), (True, ""), (False, "truncated")]
    assert "走吧。" in frames
    assert timeline(parse(["[B03中文。"]))[-1] == "中文。"


def test_limits_bound_discard_and_keep_following_speech_and_next_turn():
    parser = BehaviorParser("turn", max_header_chars=8, max_frames=2)
    huge = "[B03:" + "x" * 65536
    bad, = parser.feed(huge)
    assert bad.reason == "header_too_long" and len(parser._header) <= 8
    assert parser.feed(" more args]文字。") == ["文字。"]
    events = parser.feed("[B03][B06][B03][B00]结束。")
    assert [f.reason for f in events if isinstance(f, BehaviorFrame)] == ["", "frame_limit"]
    assert events[-1] == "结束。"
    parser.feed("[B0")
    parser.cancel()
    assert parser.feed("3]迟到。") == parser.finish() == []


@pytest.mark.parametrize("wrap", [("`", "`"), ("```", "```"), ("```", "````"), ("<action>", "</action>")])
def test_hidden_code_and_old_action_payloads_do_not_leak_into_tts(wrap):
    begin, end = wrap
    text = f"先说{begin}[B03]{end}再说。[B05]"
    events = parse(list(text))
    spoken = SpokenTextFilter()
    voice = "".join(spoken.feed(e) for e in events if isinstance(e, str)) + spoken.flush()
    assert voice == "先说再说。"
    assert [e.behavior_id for e in events if isinstance(e, BehaviorFrame)] == ["B05"]


def test_unterminated_legacy_payload_has_bounded_storage():
    for marker in ("<action>", "```", "`"):
        spoken = SpokenTextFilter()
        assert spoken.feed("早上好。" + marker) == "早上好。"
        for _ in range(4):
            assert spoken.feed("x" * 65536) == ""
            assert len(spoken._buffer) <= len("</action>")
        assert spoken.flush() == ""

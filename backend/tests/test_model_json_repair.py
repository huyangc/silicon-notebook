from __future__ import annotations

import inspect
import json
import sys
import types
from contextlib import contextmanager

import pytest

from app.core import model_json
from app.core.model_json import (
    ModelJsonRepairError,
    parse_model_json_object,
    validate_model_json_shape,
)


ANSWER_SCHEMA = '{"answer":"","grounded":true}'
REFLECT_SCHEMA = (
    '{"sufficient":false,"next_action":"answer|expand_graph","reason":""}'
)
PLAN_SCHEMA = '{"sub_queries":[{"query":"","types":[]}]}'
OPTIONAL_SCHEMA = '{"edge_type":null}'


@pytest.fixture
def reflect_hint():
    from app.services.prompts import reflect_schema_hint

    return reflect_schema_hint(search_chunks=True, keyword_search=True)


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize("bare_quotes", [False, True])
def test_missing_analysis_brace_preserves_findings_and_root_fields(
    reflect_hint, allow_repair, bare_quotes,
):
    conclusion = 'C. Hwang等"A low-jitter PLL"[1]指出'
    raw = (
        '{"analysis":{"findings":[{"conclusion":'
        + (f'"{conclusion}"' if bare_quotes else json.dumps(conclusion))
        + '}],"query":"PLL","keywords":["抖动"],"reason":"核实"}'
    )
    parsed = parse_model_json_object(raw, reflect_hint, allow_repair=allow_repair)
    assert parsed.missing_close_brace and not parsed.repaired
    assert parsed.inner_quotes == bare_quotes
    assert json.loads(parsed.content) == {
        "analysis": {"findings": [{"conclusion": conclusion}]},
        "query": "PLL", "keywords": ["抖动"], "reason": "核实",
    }


def test_shared_keys_stay_inside_new_sub_query(reflect_hint):
    raw = '{"new_sub_query":{"query":"PLL","reason":"核实","analysis":{},"keywords":[]} ```'
    parsed = parse_model_json_object(raw, reflect_hint, allow_repair=False)
    assert parsed.trailing_data and parsed.missing_close_brace
    assert json.loads(parsed.content) == {
        "new_sub_query": {"query": "PLL", "reason": "核实"},
        "analysis": {}, "keywords": [],
    }


def test_missing_brace_does_not_overwrite_existing_root_key(reflect_hint):
    raw = '{"query":"first","analysis":{"findings":[],"query":"second"}'
    parsed = parse_model_json_object(raw, reflect_hint, allow_repair=False)
    assert parsed.content == raw + "}"


@pytest.mark.parametrize("raw", [
    '{"analysis":{"findings":[],"query":"first","query":"second"}',
    '{"analysis":{"findings":[{"id":"first","id":"second"}]}',
    '{"query":"first","query":"second"',
])
def test_missing_brace_cannot_discard_a_duplicate_property(raw, reflect_hint):
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(raw, reflect_hint, allow_repair=True, finish_reason="stop")


def test_missing_root_brace_after_schema_object(reflect_hint):
    raw = '{"analysis":{"findings":[]}'
    parsed = parse_model_json_object(raw, reflect_hint, allow_repair=False)
    assert parsed.missing_close_brace and parsed.content == raw + "}"


@pytest.mark.parametrize("finish_reason", ["length", " MAX_TOKENS ", "content_filter"])
@pytest.mark.parametrize("raw", [
    '{"analysis":{"findings":[],"query":"q"}',
    '{"analysis":{"findings":[]}',
    '{"reason":"核实"',
])
def test_truncation_never_inserts_a_closer(raw, finish_reason, reflect_hint):
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(raw, reflect_hint, allow_repair=True, finish_reason=finish_reason)


@pytest.mark.parametrize("raw", [
    '{"analysis":{"findings":[],"unresolved":[],"next_action":"search_chunks","query":"PLL","extra":true}',
    '{"analysis":{"next_action":"search_chunks","query":"PLL"}',
    '{"query":"first","analysis":{"findings":[],"reason":"核实","query":"second"}',
])
def test_ambiguous_root_suffix_inside_nested_object_is_rejected(raw, reflect_hint):
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(raw, reflect_hint, allow_repair=True, finish_reason="stop")


@pytest.mark.parametrize("finish_reason", ["", "unknown"])
def test_missing_root_brace_after_scalar_requires_stop(finish_reason):
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(
            '{"answer":"x","grounded":true', ANSWER_SCHEMA,
            allow_repair=True, finish_reason=finish_reason,
        )


def test_stop_allows_missing_root_brace_after_scalar():
    raw = '{"answer":"x","grounded":true'
    parsed = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=False, finish_reason=" STOP ")
    assert parsed.missing_close_brace and parsed.content == raw + "}"


@pytest.mark.parametrize("raw", [
    '{"answer": {"answer":"x","grounded":true}',
    '{"answer":"unfinished', '{"answer":["open"', '{"answer":[1}',
    '{"answer":{"x":1', '{"answer":"x"} 以上',
    '{"analysis":{"findings":[],"query":"q"}\n注意：上一条JSON中字段有误',
])
def test_stop_cannot_complete_other_structural_faults(raw, reflect_hint):
    hint = reflect_hint if "analysis" in raw else ANSWER_SCHEMA
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(raw, hint, allow_repair=True, finish_reason="stop")


@pytest.mark.parametrize("answer", ['频率为"100 MHz"时', 'C. Hwang等"A low-jitter PLL"[1]指出'])
def test_numeric_text_after_inner_quote_only_absorbed_in_object_values(answer):
    parsed = parse_model_json_object(f'{{"answer":"{answer}"}}', ANSWER_SCHEMA, allow_repair=False)
    assert parsed.inner_quotes and json.loads(parsed.content)["answer"] == answer
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(f'{{"answer":["{answer}"]}}', ANSWER_SCHEMA, allow_repair=False)


@pytest.mark.parametrize(
    ("raw", "schema", "expected"),
    [
        (
            '{answer: "完整答案 [k1]", grounded: true}',
            ANSWER_SCHEMA,
            {"answer": "完整答案 [k1]", "grounded": True},
        ),
        (
            "{'answer': 'single quoted answer', 'grounded': false,}",
            ANSWER_SCHEMA,
            {"answer": "single quoted answer", "grounded": False},
        ),
        (
            '{sufficient: false next_action: answer, reason: "enough"}',
            REFLECT_SCHEMA,
            {"sufficient": False, "next_action": "answer", "reason": "enough"},
        ),
    ],
)
def test_conservative_repair_recovers_common_complete_object_faults(
    raw, schema, expected
):
    result = parse_model_json_object(raw, schema, allow_repair=True)

    assert result.repaired is True
    assert json.loads(result.content) == expected


def test_valid_json_is_returned_byte_for_byte():
    raw = '{ "answer": "原样保留", "grounded": true }'

    result = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=True)

    assert result.repaired is False
    assert result.content == raw


@pytest.mark.parametrize("raw", ["{}", '{"unrelated": 1}'])
def test_a_reply_with_none_of_the_expected_keys_is_rejected(raw):
    # The one usability gate the shared boundary keeps: a reply naming none
    # of the hint's top-level fields cannot be consumed by anyone.
    with pytest.raises(ModelJsonRepairError) as caught:
        validate_model_json_shape(raw, ANSWER_SCHEMA)

    assert caught.value.reason == "missing_expected_key"


@pytest.mark.parametrize(
    ("raw", "schema", "expected"),
    [
        (
            '{"answer": [], "grounded": true}', ANSWER_SCHEMA,
            [("answer", "invalid_type", "")],
        ),
        (
            '{"items":[{}]}', '{"items":[{"index":0}]}',
            [("items[0]", "missing_expected_key", "")],
        ),
        (
            '{"sufficient": false, "next_action": "delete_all"}', REFLECT_SCHEMA,
            [("next_action", "invalid_enum", "")],
        ),
        (
            '{"sub_queries": {"query": "q"}}', PLAN_SCHEMA,
            [("sub_queries", "invalid_type", "")],
        ),
        (
            '{"sub_queries": [{"query": 5, "types": {"a": 1}}]}', PLAN_SCHEMA,
            [
                ("sub_queries[0].query", "invalid_type", ""),
                ("sub_queries[0].types", "invalid_type", ""),
            ],
        ),
        ('{"edge_type": 7}', OPTIONAL_SCHEMA, [("edge_type", "invalid_type", "")]),
    ],
)
def test_field_level_drift_with_more_than_one_reading_is_delivered_as_written(
    raw, schema, expected,
):
    # Harness principle (2026-09-14): the prompt is precise, the boundary
    # tolerates what a model plausibly does, and the domain parser decides.
    # A wrong-typed or off-enum field used to fail the whole reply; it is now
    # delivered byte-for-byte and reported as a located deviation.
    shape = validate_model_json_shape(raw, schema)

    assert shape.content == raw
    assert not any(d.fix for d in shape.deviations)
    assert [(d.path, d.reason, d.fix) for d in shape.deviations] == expected


@pytest.mark.parametrize(
    ("raw", "schema", "content", "expected"),
    [
        # null where a value was advertised: absent and null mean the same
        # thing to every consumer, and a bare str() downstream would have
        # turned it into the literal text "None".
        (
            '{"answer": null, "grounded": true}', ANSWER_SCHEMA,
            {"grounded": True},
            [("answer", "invalid_type", "dropped")],
        ),
        (
            '{"answer": "ok", "grounded": null}', ANSWER_SCHEMA,
            {"answer": "ok"},
            [("grounded", "invalid_boolean", "dropped")],
        ),
        # quoted booleans / numbers have exactly one reading
        (
            '{"answer": "ok", "grounded": "true"}', ANSWER_SCHEMA,
            {"answer": "ok", "grounded": True},
            [("grounded", "invalid_boolean", "coerced")],
        ),
        (
            '{"answer": "ok", "grounded": " False "}', ANSWER_SCHEMA,
            {"answer": "ok", "grounded": False},
            [("grounded", "invalid_boolean", "coerced")],
        ),
        (
            '{"items":[{"index":"2"},{"index":3.0}]}', '{"items":[{"index":0}]}',
            {"items": [{"index": 2}, {"index": 3}]},
            [
                ("items[0].index", "invalid_type", "coerced"),
                ("items[1].index", "invalid_type", "coerced"),
            ],
        ),
        (
            '{"score":"0.75"}', '{"score":0.0}',
            {"score": 0.75},
            [("score", "invalid_type", "coerced")],
        ),
        # one scalar where a list of scalars was advertised
        (
            '{"sub_queries": [{"query": "q", "types": "concept"}]}', PLAN_SCHEMA,
            {"sub_queries": [{"query": "q", "types": ["concept"]}]},
            [("sub_queries[0].types", "invalid_type", "wrapped")],
        ),
        # a null list item is removed, the rest survives
        (
            '{"sub_queries": [null, {"query": "q"}]}', PLAN_SCHEMA,
            {"sub_queries": [{"query": "q"}]},
            [("sub_queries[0]", "invalid_type", "dropped")],
        ),
        # extra keys ride along untouched through a rebuild
        (
            '{"answer": null, "grounded": true, "note": {"k": [1]}}', ANSWER_SCHEMA,
            {"grounded": True, "note": {"k": [1]}},
            [("answer", "invalid_type", "dropped")],
        ),
    ],
)
def test_single_reading_deviations_are_absorbed_and_reported(
    raw, schema, content, expected,
):
    shape = validate_model_json_shape(raw, schema)

    assert any(d.fix for d in shape.deviations)
    assert json.loads(shape.content) == content
    assert [(d.path, d.reason, d.fix) for d in shape.deviations] == expected


def test_a_reply_whose_advertised_fields_are_all_null_is_unusable():
    with pytest.raises(ModelJsonRepairError) as caught:
        validate_model_json_shape('{"answer": null, "grounded": null}', ANSWER_SCHEMA)

    assert caught.value.reason == "missing_expected_key"


@pytest.mark.parametrize(
    ("raw", "reason"),
    [("[]", "non_object"), ('"text"', "non_object"), ("not json", "invalid_json")],
)
def test_the_boundary_still_refuses_non_object_replies(raw, reason):
    # Consumers call ``json.loads(raw).get(...)`` on the delivered text: the
    # lenient boundary keeps the object-ness guarantee they depend on.
    with pytest.raises(ModelJsonRepairError) as caught:
        validate_model_json_shape(raw, ANSWER_SCHEMA)

    assert caught.value.reason == reason


def test_schema_shape_validation_allows_optional_and_provider_extra_fields():
    raw = '{"answer":"ok","provider_note":"extra"}'
    shape = validate_model_json_shape(raw, ANSWER_SCHEMA)

    assert shape.deviations == ()
    assert shape.content == raw


def test_shape_deviation_report_is_bounded_but_normalisation_is_not():
    from app.core.model_json import SHAPE_DEVIATIONS_MAX

    raw = json.dumps({"sub_queries": [{"query": index} for index in range(200)]})
    shape = validate_model_json_shape(raw, PLAN_SCHEMA)
    assert len(shape.deviations) == SHAPE_DEVIATIONS_MAX
    assert shape.deviations[0].path == "sub_queries[0].query"

    # Every reported null is dropped even past the report cap.
    raw = json.dumps({"sub_queries": [None] * 200})
    shape = validate_model_json_shape(raw, PLAN_SCHEMA)
    assert len(shape.deviations) == SHAPE_DEVIATIONS_MAX
    assert json.loads(shape.content) == {"sub_queries": []}


@pytest.mark.parametrize(
    ("raw", "schema"),
    [
        (
            '{"conflict_type":"temporal","resolution":"modify",'
            '"winner_ref":"a","resolved_name":"a [2000-2005]"}',
            '{"conflict_type":"none|mutual|temporal|granularity",'
            '"resolution":"keep|discard|modify",'
            '"winner_ref":"","resolved_name":""}',
        ),
        (
            '{"sections":[],"frame":{}}',
            '{"sections":[{"title":"","sub_queries":[""]}],'
            '"frame":{"subject_kind":"","facets":[]}}',
        ),
    ],
)
def test_schema_shape_validation_accepts_current_union_contracts(raw, schema):
    validate_model_json_shape(raw, schema)


def test_schema_shape_validation_accepts_dynamic_report_frame_assignments():
    validate_model_json_shape(
        '{"markdown":"ok","claims":[{"claim_id":"c1",'
        '"frame_assignments":{"mixer":"SSM"}}]}',
        '{"markdown":"","claims":[{"claim_id":"",'
        '"frame_assignments":{"facet-id":"value"}}]}',
    )


def test_schema_shape_validation_accepts_empty_optional_validity_scope():
    validate_model_json_shape(
        '{"nodes":[{"name":"claim","validity_scope":{}}]}',
        '{"nodes":[{"name":"","validity_scope":'
        '{"region":[],"assumptions":[],"approximation":"","range":""}}]}',
    )


def test_schema_shape_validation_reports_non_string_frame_assignment_values():
    shape = validate_model_json_shape(
        '{"markdown":"ok","claims":[{"claim_id":"c1",'
        '"frame_assignments":{"mixer":["SSM"]}}]}',
        '{"markdown":"","claims":[{"claim_id":"",'
        '"frame_assignments":{"facet-id":"value"}}]}',
    )
    assert [(d.path, d.reason, d.fix) for d in shape.deviations] == [
        ("claims[0].frame_assignments[0]", "invalid_type", ""),
    ]


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ('{"answer":"token budget cut', "incomplete_object"),
        ('{"answer":"x","grounded":true', "incomplete_object"),
        ('{answer: "token budget cut}', "incomplete_object"),
        ('{answer: "token budget cut, grounded: true}', "incomplete_object"),
        ('{sub_queries:[{query:"q",types:[]}', "incomplete_object"),
        ('["answer", "grounded"]', "non_object"),
        ('{conclusion: "no advertised field"}', "missing_expected_key"),
        ('{answer: "x", garbage, grounded: true}', "unsupported_syntax"),
        (
            '{answer: "the garbage token appears", garbage, grounded: true}',
            "unsupported_syntax",
        ),
        ('{answer: "orphan", orphan, grounded: true}', "unsupported_syntax"),
        ('{answer: "x"; grounded: true}', "unsupported_syntax"),
        ('{answer: "x", grounded: True}', "unsupported_syntax"),
        ('{answer: "True", grounded: True}', "unsupported_syntax"),
        ('{answer: "False", grounded: False}', "unsupported_syntax"),
        ('{answer: "x" // comment\n, grounded: true}', "unsupported_syntax"),
        ('{grounded:true garbage, answer:"garbage"}', "unsupported_syntax"),
    ],
)
def test_repair_refuses_incomplete_or_schema_unsafe_responses(raw, reason):
    with pytest.raises(ModelJsonRepairError) as caught:
        parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=True)

    assert caught.value.reason == reason


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            '{answer: "x", grounded: true, next_action: delete_all}',
            {"answer": "x", "grounded": True, "next_action": "delete_all"},
        ),
        ('{answer: "x", grounded: false_value}', {"answer": "x", "grounded": "false_value"}),
        ('{answer: 123, grounded: true}', {"answer": 123, "grounded": True}),
        ('{answer: true, grounded: true}', {"answer": True, "grounded": True}),
    ],
)
def test_repair_delivers_off_shape_fields_for_the_parser_to_judge(raw, expected):
    # Repair restores delimiters. Whether ``answer: 123`` is acceptable is the
    # consumer's call; the boundary reports it (see
    # ``test_field_level_drift_is_reported_not_rejected``) but no longer
    # turns a recoverable reply into a malformed_response.
    result = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=True)

    assert result.repaired is True
    assert json.loads(result.content) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{sub_queries: "not-a-list"}', {"sub_queries": "not-a-list"}),
        (
            '{sub_queries: [{query: "q", types: [], unexpected: "x"}]}',
            {"sub_queries": [{"query": "q", "types": [], "unexpected": "x"}]},
        ),
    ],
)
def test_repair_keeps_extra_and_off_type_nested_fields(raw, expected):
    result = parse_model_json_object(raw, PLAN_SCHEMA, allow_repair=True)

    assert json.loads(result.content) == expected


@pytest.mark.parametrize("value", ["true", "{}", "[]", "123"])
def test_null_example_reports_non_string_values(value):
    result = parse_model_json_object(
        f'{{edge_type:{value}}}', OPTIONAL_SCHEMA, allow_repair=True
    )
    shape = validate_model_json_shape(result.content, OPTIONAL_SCHEMA)

    assert [(d.path, d.reason, d.fix) for d in shape.deviations] == [
        ("edge_type", "invalid_type", ""),
    ]


@pytest.mark.parametrize("value", ['"supports"', "null"])
def test_null_example_accepts_optional_string_or_null(value):
    result = parse_model_json_object(
        f'{{edge_type:{value}}}', OPTIONAL_SCHEMA, allow_repair=True
    )

    assert json.loads(result.content)["edge_type"] in {"supports", None}


def test_repair_off_preserves_strict_rejection():
    with pytest.raises(ModelJsonRepairError, match="invalid_json"):
        parse_model_json_object(
            '{answer: "not accepted"}', ANSWER_SCHEMA, allow_repair=False
        )


def test_repaired_string_values_must_remain_verbatim(monkeypatch):
    monkeypatch.setattr(
        "app.core.model_json.json_repair.loads",
        lambda *_args, **_kwargs: {"answer": "changed", "grounded": True},
    )

    with pytest.raises(ModelJsonRepairError, match="string_changed"):
        parse_model_json_object(
            '{answer: "original", grounded: true}',
            ANSWER_SCHEMA,
            allow_repair=True,
        )


def test_repaired_string_may_match_its_json_escaped_spelling():
    raw = r'{answer: "line\nnext and \"quoted\"", grounded: true}'

    result = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=True)

    assert json.loads(result.content) == {
        "answer": 'line\nnext and "quoted"',
        "grounded": True,
    }


def test_nested_planning_string_must_remain_verbatim(monkeypatch):
    monkeypatch.setattr(
        "app.core.model_json.json_repair.loads",
        lambda *_args, **_kwargs: {"sub_queries": [{"query": "changed"}]},
    )

    with pytest.raises(ModelJsonRepairError, match="string_changed"):
        parse_model_json_object(
            '{sub_queries: [{query: "original"}]}',
            '{"sub_queries":[{"query":""}]}',
            allow_repair=True,
        )


# ── LaTeX backslashes inside JSON strings (deepseek-flash, 2026-09-29) ──
# Built from BS so no literal backslash escape sits in this file's source.
BS = "\\"


@pytest.mark.parametrize("allow_repair", [True, False])
@pytest.mark.parametrize(
    "raw",
    [
        # Stray backslashes only.
        '{"answer":"U = 5 ' + BS + 'mathrm{V}, 50' + BS + '% of it",'
        '"grounded":true}',
        # The observed failure: paragraph breaks written as JSON escapes in
        # the same string as the LaTeX.
        '{"answer":"U = 5 ' + BS + 'mathrm{V}' + BS + 'n' + BS + 'n50' + BS
        + '% of it","grounded":true}',
    ],
)
def test_latex_backslashes_decode_to_the_characters_written(raw, allow_repair):
    # Not a repair: every workload reads them the one way they can be read.
    result = parse_model_json_object(
        raw, ANSWER_SCHEMA, allow_repair=allow_repair,
    )

    answer = json.loads(result.content)["answer"]
    assert result.stray_backslashes
    assert not result.repaired
    assert result.content == raw.replace(BS + "m", BS + BS + "m").replace(
        BS + "%", BS + BS + "%"
    )
    assert BS + "mathrm{V}" in answer
    assert "50" + BS + "% of it" in answer
    assert answer.count(BS) == 2


@pytest.mark.parametrize("allow_repair", [True, False])
def test_valid_escapes_next_to_latex_keep_their_json_meaning(allow_repair):
    raw = (
        '{"answer":"a' + BS + 'nb ' + BS + '"q' + BS + '" c' + BS + BS
        + 'd caf' + BS + 'u00e9 ' + BS + 'underline{x} ' + BS + 'u12 5' + BS
        + '%","grounded":true}'
    )

    result = parse_model_json_object(
        raw, ANSWER_SCHEMA, allow_repair=allow_repair,
    )

    assert json.loads(result.content)["answer"] == (
        'a\nb "q" c' + BS + "d caf" + chr(0xE9) + " " + BS + "underline{x} "
        + BS + "u12 5" + BS + "%"
    )


def test_strict_json_is_not_flagged_as_stray_backslashes():
    raw = '{"answer":"a' + BS + BS + 'b","grounded":true}'

    result = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=False)

    assert result.content == raw
    assert not result.stray_backslashes


def test_stray_backslashes_and_stray_closers_are_both_absorbed():
    obj = '{"answer":"50' + BS + '%","grounded":true}'

    result = parse_model_json_object(
        obj + '"}', ANSWER_SCHEMA, allow_repair=False,
    )

    assert result.trailing_data and result.stray_backslashes
    assert result.content == obj.replace(BS, BS + BS)
    assert json.loads(result.content)["answer"] == "50" + BS + "%"


def test_latex_reading_does_not_depend_on_the_repair_library(monkeypatch):
    # Stray backslashes get their reading before the library runs; when they
    # were the only fault, the library is never called.
    def fail(*_args, **_kwargs):
        raise AssertionError("json_repair must not be needed")

    monkeypatch.setattr("app.core.model_json.json_repair.loads", fail)

    result = parse_model_json_object(
        '{"answer":"50' + BS + '%' + BS + 'n' + BS + 'mathrm{V}",'
        '"grounded":true}',
        ANSWER_SCHEMA,
        allow_repair=True,
    )

    assert json.loads(result.content)["answer"] == (
        "50" + BS + "%\n" + BS + "mathrm{V}"
    )


def test_latex_next_to_a_syntax_fault_is_read_literally_by_the_repair():
    raw = '{answer: "50' + BS + '% ' + BS + 'n' + BS + 'mathrm{V}", grounded: true}'

    result = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=True)

    assert result.repaired
    assert json.loads(result.content)["answer"] == (
        "50" + BS + "% \n" + BS + "mathrm{V}"
    )


def test_latex_next_to_a_syntax_fault_stays_strict_when_repair_is_off():
    # The unquoted key is a repair; the backslash reading does not excuse it.
    with pytest.raises(ModelJsonRepairError, match="invalid_json"):
        parse_model_json_object(
            '{answer: "50' + BS + '%", grounded: true}',
            ANSWER_SCHEMA,
            allow_repair=False,
        )


def test_latex_reading_does_not_excuse_a_changed_string(monkeypatch):
    # Dropping the backslash is a change to what the model wrote.
    monkeypatch.setattr(
        "app.core.model_json.json_repair.loads",
        lambda *_args, **_kwargs: {"answer": "50% of it", "grounded": True},
    )

    with pytest.raises(ModelJsonRepairError, match="string_changed"):
        parse_model_json_object(
            '{answer: "50' + BS + '% of it", grounded: true}',
            ANSWER_SCHEMA,
            allow_repair=True,
        )


# ── codex #720 R1 ──────────────────────────────────────────────────────────


def test_absorption_does_not_depend_on_the_diagnostic_cap():
    from app.core.model_json import SHAPE_DEVIATIONS_MAX

    # 32 report-only deviations fill the cap; a null AFTER them must still be
    # dropped from the delivered content.
    items = [{"query": index} for index in range(SHAPE_DEVIATIONS_MAX)]
    items.append({"query": None, "types": []})
    shape = validate_model_json_shape(json.dumps({"sub_queries": items}), PLAN_SCHEMA)

    assert len(shape.deviations) == SHAPE_DEVIATIONS_MAX
    assert not any(d.fix for d in shape.deviations)  # the report never saw the fix …
    assert json.loads(shape.content)["sub_queries"][-1] == {"types": []}  # … but it happened


def test_frame_assignment_keys_never_reach_the_diagnostic_path():
    shape = validate_model_json_shape(
        '{"markdown":"ok","claims":[{"claim_id":"c1",'
        '"frame_assignments":{"private source text":["SSM"]}}]}',
        '{"markdown":"","claims":[{"claim_id":"",'
        '"frame_assignments":{"facet-id":"value"}}]}',
    )
    [deviation] = shape.deviations
    assert deviation.path == "claims[0].frame_assignments[0]"
    assert "private" not in deviation.path


def test_non_finite_numeric_strings_are_not_coerced():
    shape = validate_model_json_shape('{"score":"1e999"}', '{"score":0.0}')

    assert shape.content == '{"score":"1e999"}'
    assert [(d.path, d.reason, d.fix) for d in shape.deviations] == [
        ("score", "invalid_type", ""),
    ]


def test_a_rewritten_reply_carrying_nan_fails_through_the_malformed_path():
    with pytest.raises(ModelJsonRepairError) as caught:
        validate_model_json_shape(
            '{"score": NaN, "note": null}', '{"score":0.0,"note":""}'
        )

    assert caught.value.reason == "non_finite_number"


@pytest.mark.parametrize(
    "raw",
    ['{"score": NaN}', '{"score": Infinity}', '{"score": -Infinity}', '{"score": 1e999}',
     '{"score": 0.5, "nested": {"x": [NaN]}}'],
)
def test_non_finite_numbers_are_rejected_on_the_strict_path(raw):
    # codex #720 R7: json.loads accepts these; a +inf confidence would clamp
    # to 1.0 downstream. One boundary check, no per-consumer guards.
    with pytest.raises(ModelJsonRepairError) as caught:
        validate_model_json_shape(raw, '{"score":0.0,"nested":{"x":[0.0]}}')

    assert caught.value.reason == "non_finite_number"


@pytest.mark.parametrize("scalar", ["true", "7", '"text"', "1.5"])
def test_a_scalar_where_a_list_of_objects_was_advertised_is_dropped(scalar):
    # codex #720 R10: consumers iterate these collections; a scalar has no
    # reading, so it is delivered as absent rather than as a TypeError.
    raw = '{"nodes":[{"name":"a"}],"edges":' + scalar + '}'
    shape = validate_model_json_shape(raw, '{"nodes":[{"name":""}],"edges":[{"type":""}]}')

    assert json.loads(shape.content) == {"nodes": [{"name": "a"}]}
    assert [(d.path, d.reason, d.fix) for d in shape.deviations] == [
        ("edges", "invalid_type", "dropped"),
    ]


def test_a_scalar_for_the_only_advertised_collection_is_unusable():
    with pytest.raises(ModelJsonRepairError) as caught:
        validate_model_json_shape('{"sub_queries": "not-a-list"}', PLAN_SCHEMA)

    assert caught.value.reason == "missing_expected_key"


SECTION_SCHEMA = '{"markdown":"","grounded":true}'


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize("trailer", ['"}', "}", '\n"}\n', "]}", "```"])
def test_complete_object_with_stray_closers_is_delivered_verbatim(
    trailer, allow_repair
):
    # deepseek-flash report section, 2026-09-29: a whole valid object then an
    # extra ``"}``. Strict ``json.loads`` said "Extra data" and the section
    # was lost; the object itself is complete and needs no repair.
    obj = '{"markdown": "## 小节\\n正文 [k1]", "grounded": true}'

    result = parse_model_json_object(
        obj + trailer, SECTION_SCHEMA, allow_repair=allow_repair
    )

    assert result.trailing_data is True
    assert result.repaired is False
    assert result.content == obj
    assert validate_model_json_shape(result.content, SECTION_SCHEMA).content == obj


@pytest.mark.parametrize(
    "raw",
    [
        # The model closed early and kept writing fields: dropping them would
        # silently lose content, so this is not "noise".
        '{"markdown": "正文"}, "grounded": true}',
        # A second object has more than one reading.
        '{"markdown": "a"}{"markdown": "b"}',
        '{"markdown": "a"}\n[1]',
        # Prose after the object.
        '{"markdown": "a"} 以上',
        # Truncated: nothing complete to take.
        '{"markdown": "a", "grounded": tr',
    ],
)
def test_trailing_content_other_than_stray_closers_stays_malformed(raw):
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(raw, SECTION_SCHEMA, allow_repair=False)


def test_strict_json_is_not_flagged_as_trailing_data():
    raw = '{"markdown": "a", "grounded": true}'

    result = parse_model_json_object(raw, SECTION_SCHEMA, allow_repair=False)

    assert result.trailing_data is False
    assert result.content == raw


# DeepSeek-V4-Flash answer syntheses, 2026-10-09: the reply opened twice and
# then wrote the whole answer object. 22 of 30 rejected replies parsed after
# dropping the duplicated opening; the other 8 were corrupted fragments.
DUPLICATED_ANSWER = '{"answer": "完整答案 [k1]", "grounded": true}'


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize(
    ("prefix", "trailer"),
    [
        ('{"', ""),
        ("{\n", ""),
        ('{ " ', ""),
        ("  {\n  ", "\n"),
        # The model closed the duplicated opening too.
        ('{"', "}"),
        ("{", '"}\n'),
    ],
)
def test_a_duplicated_opening_is_read_as_the_object_written(
    prefix, trailer, allow_repair
):
    result = parse_model_json_object(
        prefix + DUPLICATED_ANSWER + trailer,
        ANSWER_SCHEMA,
        allow_repair=allow_repair,
    )

    assert result.duplicated_open is True
    assert result.repaired is False
    assert result.stray_backslashes is False
    assert result.trailing_data is bool(trailer.strip())
    assert result.content == DUPLICATED_ANSWER
    shape = validate_model_json_shape(result.content, ANSWER_SCHEMA)
    assert shape.content == DUPLICATED_ANSWER


@pytest.mark.parametrize("allow_repair", [False, True])
def test_a_duplicated_opening_reads_stray_backslashes_after_the_prefix(
    allow_repair,
):
    # The stray quote of ``{"{`` flips every quote after it; read over the
    # whole reply, ``don't`` would open a string and ``50\%`` would be missed.
    bs = "\\"
    obj = '{"answer": "don\'t drop 50' + bs + '% ' + bs + 'mathrm{V}", "grounded": true}'

    result = parse_model_json_object(
        '{"' + obj, ANSWER_SCHEMA, allow_repair=allow_repair,
    )

    assert result.duplicated_open and result.stray_backslashes
    assert json.loads(result.content) == {
        "answer": "don't drop 50" + bs + "% " + bs + "mathrm{V}",
        "grounded": True,
    }


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize(
    ("raw", "schema"),
    [
        # Corrupted fragments from the same day: nothing usable to take.
        ('{"{ }', ANSWER_SCHEMA),
        ('{"{\n  \n}', ANSWER_SCHEMA),
        ('{"  ', ANSWER_SCHEMA),
        # Truncated after the duplicated opening.
        ('{"{"answer": "部分答', ANSWER_SCHEMA),
        # Two objects side by side, or the inner object followed by fields:
        # the inner object is a nested value, not the reply.
        ('{ {"answer": "a"}, {"answer": "b"} }', ANSWER_SCHEMA),
        ('{"{"answer":"a"}": 1, "grounded": true}', ANSWER_SCHEMA),
        # A lost ``"sections":[`` prefix: the inner object is an array item
        # that happens to share ``title`` with the hint.
        (
            '{"{"title": "x", "body": "y"}]}',
            '{"title":"","sections":[{"title":"","body":""}]}',
        ),
        # A dropped fragment must repeat how the text after it begins:
        # ``{"`` is not how ``{ {"answer"`` begins, nor ``{""`` how
        # ``{"answer"`` does.
        ('{"{ {"answer": "a", "grounded": true}', ANSWER_SCHEMA),
        ('{""{"answer": "a", "grounded": true}', ANSWER_SCHEMA),
        # At most one ``}`` per dropped fragment after the object.
        ('{"{"answer": "a", "grounded": true}}}', ANSWER_SCHEMA),
        # The inner object shares no field with the hint.
        ('{"{"other": "a"}', ANSWER_SCHEMA),
    ],
)
def test_a_duplicated_opening_without_one_reading_stays_malformed(
    raw, schema, allow_repair
):
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(raw, schema, allow_repair=allow_repair)


@pytest.mark.parametrize(
    ("allow_repair", "reason"),
    [(False, "invalid_json"), (True, "incomplete_object")],
)
def test_an_unusable_duplicated_opening_keeps_its_rejection_reason(
    allow_repair, reason
):
    # A fragment whose remainder is ``{}`` is not re-labelled
    # ``missing_expected_key``: the rejection reason in events.jsonl stays
    # comparable with the replies rejected before this absorption existed.
    with pytest.raises(ModelJsonRepairError) as caught:
        parse_model_json_object('{"{ }', ANSWER_SCHEMA, allow_repair=allow_repair)

    assert caught.value.reason == reason


def test_a_duplicated_opening_needs_a_schema_hint_to_corroborate_it():
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(
            '{"' + DUPLICATED_ANSWER, "", allow_repair=False,
        )


def test_valid_json_with_a_brace_key_is_not_a_duplicated_opening():
    raw = '{"{x": 1, "answer": "a", "grounded": true}'

    result = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=False)

    assert result.content == raw
    assert result.duplicated_open is False


def test_a_nested_leading_object_is_not_taken_as_the_reply():
    # The inner object is followed by more fields: it is a nested value. The
    # strict path rejects it; the repair path judges the balanced whole by its
    # own rules (keeping every field), never by the duplicated-opening reading.
    raw = '{ {"x": 1}, "answer": "a", "grounded": true}'

    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=False)
    repaired = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=True)
    assert repaired.duplicated_open is False
    assert json.loads(repaired.content)["answer"] == "a"


# DeepSeek-V4-Flash answer syntheses, 2026-10-14 (both synthesis attempts of
# one question): the reply restarted after a longer fragment than ``{"``.
# Both carried a complete answer of ~1700 characters that was discarded.
RESTARTED_ANSWER = (
    '{"answer":"一、先澄清一个概念：电压反馈的恒流应用 [k1]。'
    '\\n二、与电流反馈的区别 [k2]。","grounded":true}'
)


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize(
    "prefix",
    [
        '{"answer',  # observed: {"answer{"answer":…
        '{"answer":"',  # observed: {"answer":"{"answer":…
        '{"answer":"一、先澄',  # restarted mid-sentence
        '{"{"answer',  # two fragments, each repeated by what follows
        '{\n  "answer": "',  # the fragment indented differently
        '{"answer":"一、' * 12,  # restarted more times than are kept
    ],
)
def test_a_restarted_reply_is_read_as_the_object_written(prefix, allow_repair):
    result = parse_model_json_object(
        prefix + RESTARTED_ANSWER, ANSWER_SCHEMA, allow_repair=allow_repair,
    )

    assert result.duplicated_open is True
    assert result.repaired is False
    assert result.content == RESTARTED_ANSWER
    assert validate_model_json_shape(
        result.content, ANSWER_SCHEMA
    ).content == RESTARTED_ANSWER


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize(
    "raw",
    [
        # The fragment does not repeat the start of what follows: two
        # different answers, not a restart.
        '{"answer":"一、先{"answer":"一、后","grounded":true}',
        '{"answer":"y"{"answer":"x","grounded":true}',
        # A nested object that begins like its parent is not a restart when
        # an array opened in between.
        '{"answer":[{"answer":"x","grounded":true}',
        # A ``{`` where a value may start is a nested value as much as a
        # restart: ``answer`` holding an object is a second reading.
        '{"answer": {"answer":"x","grounded":true}',
    ],
)
def test_a_fragment_that_is_not_repeated_is_not_a_restart(raw, allow_repair):
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=allow_repair)


REPEATED_OBJECT = '{"answer": "完整答案 [k1]", "grounded": true}'


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize(
    "tail",
    [
        REPEATED_OBJECT,
        "\n" + REPEATED_OBJECT + "\n",
        REPEATED_OBJECT + REPEATED_OBJECT + '"}',
        '{"answer": "完整',  # the repeat cut short by the token budget
        REPEATED_OBJECT + '\n{"answer"',
        '{\n  "answer": "完整答案',  # re-indented while repeating
        # A re-indented whole copy, then a cut one (codex #875 R2).
        '{\n  "answer": "完整答案 [k1]",\n  "grounded": true\n}{"answer": "完',
    ],
)
def test_a_reply_written_again_after_itself_is_delivered_once(
    tail, allow_repair
):
    result = parse_model_json_object(
        REPEATED_OBJECT + tail, ANSWER_SCHEMA, allow_repair=allow_repair,
    )

    assert result.trailing_data is True
    assert result.repaired is False
    assert result.content == REPEATED_OBJECT


@pytest.mark.parametrize(
    "tail",
    [
        # Differs from the first copy: two readings.
        '{"answer": "另一个答案", "grounded": true}',
        '{"answer": "完整答案 [k1]", "grounded": false}',
        # A cut copy closed into a complete, different object.
        '{"answer": "完整"}',
        # Differs only in whitespace inside a string: still different text.
        '{"answer": "完整答案  [k1]", "grounded": true}',
        # A repeat followed by something that is not.
        REPEATED_OBJECT + " 以上",
    ],
)
def test_a_second_object_that_is_not_a_repeat_stays_malformed(tail):
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(
            REPEATED_OBJECT + tail, ANSWER_SCHEMA, allow_repair=False,
        )


@pytest.mark.parametrize("allow_repair", [False, True])
def test_raw_control_characters_in_strings_are_read_as_written(allow_repair):
    raw = '{"answer":"第一段\n\n第二段\t[k1]\r","grounded":true}'

    result = parse_model_json_object(
        raw, ANSWER_SCHEMA, allow_repair=allow_repair,
    )

    assert result.control_chars is True
    assert result.repaired is False
    assert result.content == (
        '{"answer":"第一段\\n\\n第二段\\t[k1]\\r","grounded":true}'
    )
    assert json.loads(result.content)["answer"] == "第一段\n\n第二段\t[k1]\r"


def test_control_characters_between_tokens_are_not_flagged():
    raw = '{\n\t"answer": "a",\r\n"grounded": true}'

    result = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=False)

    assert result.content == raw
    assert result.control_chars is False


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize(
    ("raw", "answer"),
    [
        (
            '{"answer":"所谓"恒流"模式 [k1]","grounded":true}',
            '所谓"恒流"模式 [k1]',
        ),
        # Local llm.jsonl, deepseek-flash: one quote escaped, its partner not.
        (
            '{"answer":"采用特殊 \\"|DSML|" token [k1]","grounded":true}',
            '采用特殊 "|DSML|" token [k1]',
        ),
        (
            '{"answer":"in the "Knowledge & Reasoning" category",'
            '"grounded":true}',
            'in the "Knowledge & Reasoning" category',
        ),
        # In an object value, unkeyed items are not JSON: prose spacing
        # around quotes has one reading.
        (
            '{"answer":"the "foo" mode","grounded":true}',
            'the "foo" mode',
        ),
        # A citation or LaTeX braces after a quote are text, not a value.
        (
            '{"answer":"所谓"恒流"[k1] 与 "f"{x} 写法","grounded":true}',
            '所谓"恒流"[k1] 与 "f"{x} 写法',
        ),
        # Combined with the other literal readings.
        (
            '{"answer":"“50\\%” 与 "50\\%"\n第二段","grounded":true}',
            '“50\\%” 与 "50\\%"\n第二段',
        ),
    ],
)
def test_an_unescaped_quote_inside_a_value_is_read_as_text(
    raw, answer, allow_repair
):
    result = parse_model_json_object(
        raw, ANSWER_SCHEMA, allow_repair=allow_repair,
    )

    assert result.inner_quotes is True
    assert result.repaired is False
    assert json.loads(result.content) == {"answer": answer, "grounded": True}


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize(
    "raw",
    [
        # A quote followed by ``:`` may start a key, one followed by another
        # quote may be a lost comma: neither has a single reading.
        '{"answer":"标题 "注意": 内容","grounded":true}',
        '{"answer":"什么是"恒流"", "grounded":true}',
        '{"answer":"a" "b","grounded":true}',
        # A quote followed by ``,`` closes the string; what follows is then
        # not JSON, so the reply has no reading.
        '{"answer":"他说 "好", 然后","grounded":true}',
        # Truncated inside the quoted text.
        '{"answer":"所谓"恒流',
        # An odd number of quotes when the string would close: the closing
        # quote may as well be the partner of the one read as text, so the
        # string may end here or later -- splitting, truncating or
        # inventing fields depending on the reading.
        '{"answer":"这种模式叫"恒流"}',
        '{"answer":"他说"好"}"}',
        '{"answer":"列出 "a", "b": "c"}',
        '{"answer":"x","grounded":true,"queries":["a, "b"]}',
        '{"answer":"x","grounded":true,"queries":["电源 "恒流", "恒压"]}',
        # Lost commas around a JSON literal or number: read as text, three
        # values would become one string (codex #875 R2).
        '{"answer":"x","grounded":true,"queries":["first" null "second"]}',
        '{"answer":"x","grounded":true,"queries":["first" 2 "second"]}',
        '{"answer":"x","grounded":true,"queries":["a" true "b"]}',
        # ...or around a single-quoted value (codex #875 R4).
        '{"answer":"x","grounded":true,"queries":["first" \'mid\' "last"]}',
        # Inside an array, whitespace after the quote: three items may have
        # lost their commas around a bare one.
        '{"answer":"x","grounded":true,"queries":["first" second "third"]}',
        '{"answer":"x","grounded":true,"queries":["the "foo" mode"]}',
        '{"answer":"x","grounded":true,"queries":["first"second"third"]}',
        '{"answer":"x","grounded":true,"queries":["所谓"恒流"模式"]}',
    ],
)
def test_an_inner_quote_without_one_reading_stays_malformed(raw, allow_repair):
    with pytest.raises(ModelJsonRepairError):
        parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=allow_repair)


# Loop iterations ``parse_model_json_object`` may spend per character of a
# degenerate reply. The reader makes a fixed number of linear passes (the
# literal readings, the restart scan and its comparison budget of four
# passes, the repeat check); the replies below measure at most 7 per
# character on CPython 3.13 and 3.14. The cap leaves room for another pass
# or two, while a superlinear scan of a 200k-character run costs on the
# order of 100k per character.
_LOOP_STEPS_PER_CHAR = 16


class _LoopStepCapExceeded(Exception):
    pass


class _LoopSteps:
    __slots__ = ("total", "watched")

    def __init__(self) -> None:
        self.total = 0  # every loop iteration in the module
        self.watched = 0  # those in the watched function


def _module_code_objects(module: types.ModuleType) -> list[types.CodeType]:
    """Code of every function and method defined in ``module``, nested
    functions and generator expressions included."""
    found: list[types.CodeType] = []

    def walk(code: types.CodeType) -> None:
        found.append(code)
        for const in code.co_consts:
            if isinstance(const, types.CodeType):
                walk(const)

    def visit(value: object) -> None:
        if isinstance(value, property):
            for accessor in (value.fget, value.fset, value.fdel):
                visit(accessor)
            return
        value = inspect.unwrap(value) if callable(value) else value
        if (
            isinstance(value, types.FunctionType)
            and value.__module__ == module.__name__
        ):
            walk(value.__code__)

    for value in vars(module).values():
        if isinstance(value, type) and value.__module__ == module.__name__:
            for member in vars(value).values():
                visit(member.__func__ if isinstance(
                    member, (staticmethod, classmethod)) else member)
        else:
            visit(value)
    return found


@contextmanager
def _counted_loop_steps(
    module: types.ModuleType, cap: int, *, watched: types.FunctionType,
):
    """Count loop iterations (backward jumps) executed in ``module``'s code.

    ``sys.monitoring`` reports each jump; only those to an earlier
    instruction -- the next iteration of a ``for`` or ``while``, or a
    ``continue`` -- are counted, and those in ``watched`` separately as
    well. The count depends only on the input and the code, never on
    machine load. Past ``cap`` every further iteration raises, so a
    superlinear scan fails at once instead of running on. Work done inside
    one C call (``str.find``, the JSON decoder, a regex) is not counted;
    what this guards is the Python-level scanning.
    """
    monitoring = sys.monitoring
    tool = next(
        (tool for tool in (3, 4, 0, 2, 5, 1) if monitoring.get_tool(tool) is None),
        None,
    )
    if tool is None:
        pytest.fail("no free sys.monitoring tool id")
    steps = _LoopSteps()
    codes = _module_code_objects(module)
    watched_code = watched.__code__
    assert watched_code in codes

    def on_jump(code, source, destination):
        if destination > source:
            return
        steps.total += 1
        if code is watched_code:
            steps.watched += 1
        if steps.total > cap:
            raise _LoopStepCapExceeded(
                f"more than {cap} loop iterations; last in {code.co_qualname}"
            )

    monitoring.use_tool_id(tool, "model-json-loop-steps")
    try:
        monitoring.register_callback(tool, monitoring.events.JUMP, on_jump)
        for code in codes:
            monitoring.set_local_events(tool, code, monitoring.events.JUMP)
        yield steps
    finally:
        for code in codes:
            monitoring.set_local_events(tool, code, monitoring.events.NO_EVENTS)
        monitoring.register_callback(tool, monitoring.events.JUMP, None)
        monitoring.free_tool_id(tool)


@pytest.mark.parametrize(
    "raw",
    [
        "{" * 20000,
        "{ " * 20000,
        '{"answer":"x"}' * 2000 + "junk",
        '{"answer":"一、' * 4000,
        "{} " * 200000 + "x",
        # Whitespace skipped while comparing is charged too (codex #875 R1).
        "{" + " " * 200000 + '"nodes":[' + "{} " * 200000 + "cut",
        '{"nodes":[' + ",".join(
            '{"local_id":"n%d","name":"x"}' % index for index in range(5000)
        ) + ',{"local_id":"cut',
    ],
)
def test_degenerate_replies_are_rejected_in_linear_work(raw):
    # Every non-strict reply that opens with ``{`` reaches the restart scan;
    # a model looping on one fragment must not hold a request thread. The
    # reader's work is counted as loop iterations, not timed: a wall-clock
    # bound flaked on a loaded CI runner (2.37s against 2.0s for a case that
    # takes 0.3s alone), while a superlinear scan of these 20k-800k character
    # replies would run thousands of iterations per character.
    cap = _LOOP_STEPS_PER_CHAR * len(raw)
    with _counted_loop_steps(
        model_json, cap, watched=model_json._restart_points,
    ) as steps:
        with pytest.raises(ModelJsonRepairError):
            parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=False)
    assert steps.total <= cap
    # Not vacuous: the count saw the restart scan, and at least one pass
    # over the reply.
    assert steps.watched > 0
    assert steps.total >= len(raw)


@pytest.mark.parametrize("allow_repair", [False, True])
@pytest.mark.parametrize(
    "raw",
    [
        # Lost commas around a container (codex #875 R3): read as text, the
        # values around it would merge into one string.
        '{"answer":"x","grounded":true,"queries":["first" [] "second"]}',
        '{"answer":"x","grounded":true,"queries":["first" ["b"] "second"]}',
        '{"answer":"x","grounded":true,"queries":["first" [1] "second"]}',
        '{"answer":"x","grounded":true,"queries":["first" {} "second"]}',
        '{"answer":"x","grounded":true,"queries":["first" {"a":1} "s"]}',
    ],
)
def test_a_container_after_an_inner_quote_is_never_read_as_text(
    raw, allow_repair
):
    # Strict workloads reject; repair workloads judge the reply by the
    # repair path's own rules (restoring commas), never as one merged string.
    if not allow_repair:
        with pytest.raises(ModelJsonRepairError):
            parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=False)
        return
    try:
        result = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=True)
    except ModelJsonRepairError:
        return
    assert result.inner_quotes is False
    assert "first" in json.loads(result.content)["queries"]


def test_whitespace_before_an_array_delimiter_still_closes_the_string():
    # codex #875 R5: a normally spaced array beside an inner-quote answer
    # must not abort the reading.
    result = parse_model_json_object(
        '{"answer":"所谓"恒流"模式","grounded":true,"queries":["a" , "b" ]}',
        ANSWER_SCHEMA, allow_repair=False,
    )

    assert result.inner_quotes is True
    assert json.loads(result.content)["queries"] == ["a", "b"]


def test_a_nested_value_with_the_same_key_is_not_unwrapped():
    # Read as written, ``answer`` holds an object; the shape walk reports
    # that to the consumer. Unwrapping it as a restart would turn an
    # off-shape reply into a conforming one.
    result = parse_model_json_object(
        '{"answer":{"answer":"所谓"恒流"模式"}}', ANSWER_SCHEMA,
        allow_repair=False,
    )

    assert result.duplicated_open is False
    assert json.loads(result.content) == {"answer": {"answer": '所谓"恒流"模式'}}


def test_a_quote_inside_a_key_is_never_read_as_text():
    # ``{"{"answer"`` read with inner quotes would make the key ``{"answer``
    # and keep ``grounded``: a usable-looking reply with the answer gone.
    # Keys never take that reading; the restart reading finds the answer.
    result = parse_model_json_object(
        '{"{"answer":"a","grounded":true}', ANSWER_SCHEMA, allow_repair=False,
    )

    assert result.duplicated_open is True
    assert result.inner_quotes is False
    assert json.loads(result.content) == {"answer": "a", "grounded": True}


def test_strict_json_with_escaped_quotes_is_not_flagged():
    raw = '{"answer":"所谓\\"恒流\\"","grounded":true}'

    result = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=False)

    assert result.content == raw
    assert result.inner_quotes is False


OUTLINE_SCHEMA = '{"sections":[{"title":"","scope":"","sub_queries":[""]}]}'


@pytest.mark.parametrize(
    ("raw", "schema"),
    [
        # Two adjacent strings: json-repair kept only the first as the body
        # and turned the second, with the field after it, into one key.
        ('{"markdown":"正文 A 段" "正文 B 段","grounded":true}', SECTION_SCHEMA),
        ('{"markdown":"第一段", "第二段" ,"grounded":true}', SECTION_SCHEMA),
        ('{"markdown":"正文 [k1]。" "正文","grounded":true,}', SECTION_SCHEMA),
        # A repeated key under repair kept only the last outline.
        (
            '{"sections":[{"title":"一","scope":"a"}],'
            '"sections":[{"title":"二"}],}',
            OUTLINE_SCHEMA,
        ),
        ('{answer: "a", answer: "b", grounded: true}', ANSWER_SCHEMA),
    ],
)
def test_repair_rejects_text_that_moved_or_vanished(raw, schema):
    with pytest.raises(ModelJsonRepairError) as caught:
        parse_model_json_object(raw, schema, allow_repair=True)

    assert caught.value.reason == "string_changed"


@pytest.mark.parametrize(
    ("raw", "schema", "expected"),
    [
        (
            '{"markdown":"第一段\n第二段 50\\% [k1]。" "grounded":true,}',
            SECTION_SCHEMA,
            {"markdown": "第一段\n第二段 50\\% [k1]。", "grounded": True},
        ),
        (
            "{'markdown':'他说\"好\" [k1]。','grounded':true}",
            SECTION_SCHEMA,
            {"markdown": '他说"好" [k1]。', "grounded": True},
        ),
        (
            '{"sections":[{"title":"一","scope":"a" "sub_queries":["q1" "q2"]},'
            '{"title":"二" "scope":"b"}]}',
            OUTLINE_SCHEMA,
            {"sections": [
                {"title": "一", "scope": "a", "sub_queries": ["q1", "q2"]},
                {"title": "二", "scope": "b"},
            ]},
        ),
        (
            '{answer: "x", grounded: true, score: 1.50, n: -2,}',
            ANSWER_SCHEMA,
            {"answer": "x", "grounded": True, "score": 1.5, "n": -2},
        ),
    ],
)
def test_repair_that_restores_delimiters_keeps_every_token(raw, schema, expected):
    repaired = parse_model_json_object(raw, schema, allow_repair=True)

    assert repaired.repaired is True
    assert json.loads(repaired.content) == expected


@pytest.mark.parametrize(
    ("raw", "answer"),
    [
        # codex #835 R1: single-quoted escapes are read as the repair parser
        # reads them, so a faithful repair is not refused as string_changed.
        ("{'answer': 'He said \\\"yes\\\"', 'grounded': true}", 'He said "yes"'),
        ("{'answer': '50\\%', 'grounded': true}", "50\\%"),
        ("{'answer': 'say \"hi\"', 'grounded': true}", 'say "hi"'),
    ],
)
def test_single_quoted_escapes_keep_a_faithful_repair(raw, answer):
    repaired = parse_model_json_object(raw, ANSWER_SCHEMA, allow_repair=True)

    assert json.loads(repaired.content) == {"answer": answer, "grounded": True}


def _conforming_reflect_reply() -> tuple[str, str]:
    """A reply the strict reflect schema accepts: every unused branch null."""
    from app.core.model_schema import (
        response_format_for_hint, validate_structured_response,
    )
    from app.services import prompts

    hint = prompts.reflect_schema_hint(
        ("text",), ("Concept",), True, True, True, True,
    )
    response_format = response_format_for_hint(hint)
    assert response_format is not None
    schema = response_format["json_schema"]["schema"]
    payload = dict.fromkeys(schema["properties"])
    payload.update(sufficient=True, next_action="answer", reason="证据充分")
    raw = json.dumps(payload, ensure_ascii=False)
    assert validate_structured_response(raw, response_format)
    return raw, hint


def test_conforming_nulls_are_removed_without_being_reported():
    raw, hint = _conforming_reflect_reply()

    shape = validate_model_json_shape(raw, hint)

    assert shape.deviations == ()
    assert json.loads(shape.content) == {
        "sufficient": True, "next_action": "answer", "reason": "证据充分",
    }


@pytest.mark.parametrize(
    ("raw", "hint", "path"),
    [
        # A required root field: the strict projection rejects this null.
        ('{"answer":null,"grounded":true}', '{"answer":"","grounded":true}', "answer"),
        # A list item: strict list items are never nullable.
        ('{"tags":["a",null]}', '{"tags":[""]}', "tags[1]"),
    ],
)
def test_nulls_the_strict_projection_would_reject_are_still_reported(raw, hint, path):
    shape = validate_model_json_shape(raw, hint)

    assert [(item.path, item.fix) for item in shape.deviations] == [(path, "dropped")]


def test_nested_and_optional_root_nulls_are_not_drift():
    # KG nodes spell an unused validity_scope/steps as null; paper metadata
    # spells every bibliography field of a non-paper as null.
    kg = validate_model_json_shape(
        '{"nodes":[{"name":"a","validity_scope":null,"steps":null}],"edges":[]}',
        '{"nodes":[{"name":"","validity_scope":{"range":""},'
        '"steps":[{"name":""}]}],"edges":[{"source":0}]}',
    )
    paper = validate_model_json_shape(
        '{"is_paper":false,"title":null,"year":null}',
        '{"is_paper":true,"title":"","year":0}',
    )

    assert kg.deviations == () and paper.deviations == ()
    assert json.loads(paper.content) == {"is_paper": False}


def test_a_null_in_a_positional_list_stays_in_place_and_is_reported():
    shape = validate_model_json_shape(
        '{"nodes":[null,{"name":"a"}],"edges":[]}',
        '{"nodes":[{"name":""}],"edges":[{"source":0}]}',
    )

    assert json.loads(shape.content)["nodes"] == [None, {"name": "a"}]
    assert [(item.path, item.fix) for item in shape.deviations] == [("nodes[0]", "")]


def test_list_items_still_report_drift_from_the_first_example_item():
    # The strict schema admits every advertised item kind; the shape walk
    # judges items by the first example only, and that mismatch still counts.
    shape = validate_model_json_shape('{"values":[2]}', '{"values":["example",1]}')

    assert [(item.path, item.reason) for item in shape.deviations] == [
        ("values[0]", "invalid_type"),
    ]

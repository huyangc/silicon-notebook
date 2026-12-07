"""Concept ranking reflection: gates, parsing, live state and stable paging."""
import base64
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.core.ask_retrieval_policy import ask_retrieval_limits
from app.domain.concept_ranking_contracts import CONCEPT_RANK_PAGE_SIZE
from app.services.cancellation import AskCancelled
from app.services.collection_catalog import ENUMERABLE_ELEMENT_KINDS, ENUMERABLE_KG_OBJECT_TYPES
from app.services.concept_ranking import (
    ConceptRankComputation,
    ConceptRankPage,
    ConceptRankRow,
    LibraryRankCoverage,
    LibraryRanking,
    RankCursorError,
    RankCursorStaleError,
    RankRequestError,
)
from app.services.concept_ranking_paging import rank_next_cursor
from app.services.prompts import reflect_prompt, reflect_schema_hint
from app.services.reasoning_retrieval import ReasoningRetriever, ReflectDecision
from tests.model_testkit import bind_chat_client
from tests.test_peer_mode_ask_steps import _peer_scope
from tests.test_reasoning_enumeration_tools import _seed, _SeqLLM
from tests.test_reasoning_enumeration_tools import repo as repo


def _page(count=23, page_number=0, **coverage):
    rows = tuple(ConceptRankRow("nb", f"c{i}", f"概念{i}", count-i, 2*(count-i),
                               "g1" if i < 2 else "", (), "personal") for i in range(count))
    computation = ConceptRankComputation(
        "fingerprint", "主题", "all", (LibraryRanking(
            LibraryRankCoverage("nb", "测试库", path="scope_full", scope_sources=count,
                                exact=True, **coverage), rows),), (("nb", 1, 1),), "digest")
    return ConceptRankPage(computation, page_number, CONCEPT_RANK_PAGE_SIZE,
                           "next" if (page_number + 1) * CONCEPT_RANK_PAGE_SIZE < count else "")


class _Service:
    def __init__(self, error=None):
        self.calls = []
        self.computations = 0
        self.error = error

    def rank(self, notebook_id, request, **kwargs):
        self.calls.append((notebook_id, request, kwargs))
        if self.error:
            raise self.error
        memo = kwargs["memo"]
        if "fingerprint" not in memo:
            self.computations += 1
            memo["fingerprint"] = replace(_page().computation, query=request.query.strip(), scope=request.scope)
        return ConceptRankPage(memo["fingerprint"], 1 if request.cursor else 0, 20,
                               "" if request.cursor else "next")


def _retriever(repo, payload=None):
    llm = _SeqLLM([payload or {"next_action": "rank_concepts", "rank_concepts": {"query": "主题"}}])
    bind_chat_client(repo, "reasoning_agent", llm)
    retriever = ReasoningRetriever.from_repository(repo, repo.settings)
    retriever.concept_ranking = _Service()
    return retriever, llm


def _state(limits=None):
    trace = []
    return SimpleNamespace(
        enum_limits=limits or ask_retrieval_limits("exhaustive"), notebook_id="nb",
        rank_calls_used=0, rank_progress=0, rank_handles={}, rank_chains={},
        rank_memo={}, rank_log=[], rankings=[], record=trace.append, trace=trace)


@pytest.mark.parametrize("gate", ["setting", "policy", "enumeration", "seat", "zero", "spent", "no_graph"])
def test_closed_gate_removes_prompt_schema_whitelist_and_argument_parsing(repo, gate):
    retriever, llm = _retriever(repo)
    limits = ask_retrieval_limits("standard")
    kwargs = {}
    if gate == "setting":
        repo.settings.reasoning_rank_concepts_enabled = False
    elif gate == "policy":
        retriever.allow_rank_concepts = False
    elif gate == "enumeration":
        retriever.allow_enumeration = False
    elif gate == "seat":
        retriever.concept_ranking = None
    elif gate == "zero":
        limits = replace(limits, rank_calls_per_run=0)
    elif gate == "spent":
        kwargs["rank_spent"] = frozenset({"rank_concepts"})
    elif gate == "no_graph":
        kwargs["kg_actions"] = False
    decision = retriever.reflect("q", "c", limits=limits, **kwargs)
    assert decision.withheld and not decision.rank_concepts_query
    assert "rank_concepts" not in llm.reflect_prompts[0]
    assert "rank_concepts" not in llm.schema_hints[0]
    if gate != "no_graph":
        state = _state(limits)
        if gate == "spent":
            state.rank_calls_used = limits.rank_calls_per_run
        retriever._action_rank_concepts(state, ReflectDecision(next_action="rank_concepts"))
        assert state.trace[-1].detail["reason"] == "rank_concepts_unavailable"


def test_closed_ranking_prompt_and_schema_snapshot_with_other_gates_open():
    # The phase A baseline now includes the concise analysis handoff and its
    # position at the end of the reflect schema.
    common = dict(element_kinds=ENUMERABLE_ELEMENT_KINDS,
                  object_types=ENUMERABLE_KG_OBJECT_TYPES, outline=True,
                  consult_memory=True, search_chunks=True, read_document=True,
                  keyword_search=True, section_nav=True)
    prompt = reflect_prompt(
        "q", "c", **common, read_document_cap=4, section_browse_cap=4,
        section_read_cap=4, find_sources_cap=4, paper_cards_cap=4, extract_cap=4,
        answer_layout=True, rank_concepts=False)
    schema = reflect_schema_hint(**common, find_sources=True, paper_cards=True,
                                 extract=True, rank_concepts=False)
    assert hashlib.sha256(prompt.encode()).hexdigest() == "d2ec98d58dde1d20aca73672d2f1f17bd0cdacc48a696886d6aea36abb8a1a5e"
    assert hashlib.sha256(schema.encode()).hexdigest() == "f4d9a0280d57c941e4489442e383640c33f8ba69ff5512eb874c4317aaaafeae"


def test_enabled_prompt_schema_and_parser_share_the_same_action(repo):
    retriever, llm = _retriever(repo, {"next_action": "rank_concepts", "rank_concepts": {
        "query": "  主题  ", "scope": "current_notebook", "cursor": "next"}})
    decision = retriever.reflect("q", "c")
    assert not decision.withheld
    assert (decision.rank_concepts_query, decision.rank_concepts_scope, decision.rank_concepts_cursor) == (
        "主题", "current_notebook", "next")
    assert "rank_concepts" in json.loads(llm.schema_hints[0])["next_action"].split("|")
    prompt = llm.reflect_prompts[0]
    assert "- rank_concepts:" in prompt
    assert "number of distinct sources that mention it" in prompt
    assert "same_name_group" in prompt and "never sum counts across libraries" in prompt
    assert "never repeat internal codes or field names in the answer" in prompt
    assert "never suggest narrowing the selected sources" in prompt


def test_enabled_ranking_prompt_snapshot():
    prompt = reflect_prompt("q", "c", rank_concepts=True, rank_cap=3)
    assert hashlib.sha256(prompt.encode()).hexdigest() == "577be6981a6ba6a2116ee925d5c87e34ae2a82ffb21a3957821eb77654a920e9"


@pytest.mark.parametrize(("reason", "cause"), [
    ("scoped_large_notebook", "this notebook is large and only part of its sources are selected."),
    ("not_computed", "ranking data for this notebook has not been generated yet."),
    ("analysis_unavailable", "this notebook does not support this kind of count."),
    ("recount_budget_exhausted", "counting timed out."),
    ("rank_failed", "counting hit an error."),
    ("library_skipped", "1 notebook(s) could not be read."),
])
def test_failure_ledger_gives_plain_cause_and_forbids_invented_remedies(repo, reason, cause):
    retriever, _ = _retriever(repo)
    state = _state()
    kwargs = {"skipped": "read_failed"} if reason == "library_skipped" else {"reason": reason}
    page = _page(count=0, status="unavailable", **kwargs)
    retriever.concept_ranking.rank = lambda *_args, **_kwargs: page
    retriever._action_rank_concepts(state, ReflectDecision(next_action="rank_concepts"))
    ledger = retriever._rank_ledger(state)
    assert "Counting did not complete. Do not infer which items are mentioned most from retrieved samples." in ledger
    assert "Never mention internal codes, field names or flags" in ledger
    assert "do not propose other remedies" in ledger
    assert "never suggest narrowing the selected sources." in ledger
    assert f"Cause: {cause}" in ledger
    assert reason not in ledger


@pytest.mark.parametrize("scope", ["wrong", [], True])
def test_invalid_scope_becomes_default(repo, scope):
    retriever, _ = _retriever(repo, {"next_action": "rank_concepts", "rank_concepts": {"scope": scope}})
    assert retriever.reflect("q", "c").rank_concepts_scope == ""


def test_peer_scope_has_no_current_notebook_knob(repo):
    retriever, llm = _retriever(repo, {"next_action": "rank_concepts", "rank_concepts": {"scope": "current_notebook"}})
    with _peer_scope(("nb", "other")):
        decision = retriever.reflect("q", "c")
    assert decision.rank_concepts_scope == ""
    assert "scope" not in json.loads(llm.schema_hints[0])["rank_concepts"]


@pytest.mark.parametrize("field", ["query", "cursor"])
def test_fail_closed_length_gate_sees_untruncated_fields(repo, field):
    retriever, _ = _retriever(repo, {"next_action": "rank_concepts", "rank_concepts": {field: "x"*2001}})
    retriever.fail_closed = True
    with pytest.raises(ValueError, match="too long"):
        retriever.reflect("q", "c")


def test_empty_query_is_valid_in_fail_closed_mode(repo):
    retriever, _ = _retriever(repo, {"next_action": "rank_concepts"})
    retriever.fail_closed = True
    assert retriever.reflect("q", "c").next_action == "rank_concepts"


def test_calls_include_paging_handles_are_stable_and_memo_is_shared(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    first = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, first)
    retriever._action_rank_concepts(state, first)
    assert state.rank_calls_used == 2 and state.rank_progress == 20
    assert retriever.concept_ranking.computations == 1
    assert "cursor=c1:p1" in retriever._rank_ledger(state)
    retriever._action_rank_concepts(state, replace(first, rank_concepts_cursor="c1:p1"))
    assert state.rank_calls_used == 3 and state.rank_progress == 23
    assert len(state.rankings) == 1 and state.rankings[0].fetched_pages == (0, 1)
    assert state.rank_handles[("nb", "c0")] == "c1"
    assert state.rank_handles[("nb", "c22")] == "c23"
    assert state.rankings[0].last_page_rows[0].canonical_id == "c20"
    for trace in state.trace:
        assert trace.detail["listed"] == trace.detail["returned_total"]
        assert "result_ids" not in trace.detail
    ledger = retriever._rank_ledger(state)
    assert "c21 概念20" in ledger and "范围来源数 23" in ledger
    assert "exact=True" in ledger and "剩余 1 次" in ledger
    assert all(call[1].page_size == CONCEPT_RANK_PAGE_SIZE for call in retriever.concept_ranking.calls)


def test_budget_exhaustion_does_not_invoke_service(repo):
    retriever, _ = _retriever(repo)
    state = _state(ask_retrieval_limits("overview"))
    retriever._action_rank_concepts(state, ReflectDecision())
    assert retriever._rank_spent(state) == frozenset({"rank_concepts"})
    retriever._action_rank_concepts(state, ReflectDecision(rank_concepts_cursor="c1:p1"))
    assert len(retriever.concept_ranking.calls) == 1
    assert state.trace[-1].detail["reason"] == "rank_concepts_unavailable"


@pytest.mark.parametrize("error,reason", [
    (RankCursorStaleError(), "rank_cursor_stale"),
    (RankCursorError(), "rank_cursor_invalid"),
    (RankRequestError(), "rank_concepts_invalid"),
    (RuntimeError(), "rank_concepts_error"),
])
def test_failures_leave_handles_unchanged_and_do_not_charge(repo, error, reason):
    retriever, _ = _retriever(repo)
    state = _state()
    retriever._action_rank_concepts(state, ReflectDecision())
    handles = dict(state.rank_handles)
    retriever.concept_ranking.error = error
    cursor = "unknown:p1" if reason == "rank_cursor_invalid" else "c1:p1"
    retriever._action_rank_concepts(state, ReflectDecision(rank_concepts_cursor=cursor))
    assert state.rank_handles == handles and state.rank_calls_used == 1
    assert state.trace[-1].detail["reason"] == reason
    if reason == "rank_cursor_stale":
        assert "已发的句柄不变" in retriever._rank_ledger(state)


def test_cancellation_propagates_but_strict_ordinary_failure_is_an_outcome(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    retriever.concept_ranking.error = AskCancelled()
    with pytest.raises(AskCancelled):
        retriever._action_rank_concepts(state, ReflectDecision())
    retriever.concept_ranking.error = RuntimeError("failed")
    retriever.fail_closed = True
    retriever._action_rank_concepts(state, ReflectDecision())
    assert state.rankings[0].computation.libraries[0].coverage.reason == "rank_failed"


def test_full_run_dispatches_ranking_and_returns_outcome_and_ledger(repo):
    nb = _seed(repo)
    retriever, llm = _retriever(repo)
    result = retriever.run(nb.id, "哪些概念最常被提及", "", limits=ask_retrieval_limits("standard"))
    assert len(result.rankings) == 1
    assert len(result.rankings[0].last_page_rows) == CONCEPT_RANK_PAGE_SIZE
    assert any(step.step_type == "rank_concepts" for step in result.trace)
    assert "c1 概念0" in llm.reflect_prompts[1]
    assert "同名组 g1" in llm.reflect_prompts[1]


def test_short_cursor_round_trip_preserves_service_snapshot_validation(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    decision = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, decision)
    retriever._action_rank_concepts(state, replace(decision, rank_concepts_cursor="c1:p1"))
    encoded = retriever.concept_ranking.calls[-1][1].cursor
    decoded = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    assert decoded == {"v": 2, "f": "fingerprint", "p": 1, "l": 20,
                       "s": [["nb", 1, 1]], "d": "digest"}
    assert "cursor=" not in retriever._rank_ledger(state)


@pytest.mark.parametrize("library_count,quotas", [(3, (7, 7, 6)), (25, (1,) * 25)])
def test_multilibrary_pages_share_quotas_across_handles_outcomes_and_ledger(repo, library_count, quotas):
    retriever, _ = _retriever(repo)
    state = _state()
    libraries = tuple(LibraryRanking(
        LibraryRankCoverage(f"nb{i}", f"库{i}", path="scope_full", scope_sources=80, exact=True),
        tuple(ConceptRankRow(f"nb{i}", f"item{j}", f"库{i}概念{j}", 80-j, 80-j, "", (), "personal")
              for j in range(80))) for i in range(library_count))
    computation = ConceptRankComputation(
        "multi", "主题", "all", libraries,
        tuple((f"nb{i}", 1, 1) for i in range(library_count)), "digest")

    def rank(_notebook_id, request, **_kwargs):
        page_number = 0
        if request.cursor:
            decoded = json.loads(base64.urlsafe_b64decode(request.cursor + "=" * (-len(request.cursor) % 4)))
            page_number = decoded["p"]
        return ConceptRankPage(computation, page_number, 20, rank_next_cursor(computation, page_number))

    retriever.concept_ranking.rank = rank
    decision = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, decision)
    first_handles = dict(state.rank_handles)
    assert len(state.rankings[0].last_page_rows) == sum(quotas)
    assert "cursor=c1:p1" in retriever._rank_ledger(state)

    retriever._action_rank_concepts(state, replace(decision, rank_concepts_cursor="c1:p1"))
    rows = state.rankings[0].last_page_rows
    assert state.rankings[0].fetched_pages == (0, 1)
    assert len(rows) == state.trace[-1].detail["listed"] == sum(quotas)
    ledger = retriever._rank_ledger(state)
    for index, quota in enumerate(quotas):
        selected = [row for row in rows if row.notebook_id == f"nb{index}"]
        assert [row.canonical_id for row in selected] == [f"item{j}" for j in range(quota, 2 * quota)]
        assert f"库{index}概念{quota} —" in ledger
        assert f"库{index}概念0 —" not in ledger
    assert all(state.rank_handles[key] == value for key, value in first_handles.items())
    assert "cursor=c1:p2" in ledger

    if library_count > 20:
        retriever._action_rank_concepts(state, replace(decision, rank_concepts_cursor="c1:p79"))
        assert len(state.rankings[0].last_page_rows) == library_count
        assert all(row.canonical_id == "item79" for row in state.rankings[0].last_page_rows)
        assert "cursor=" not in retriever._rank_ledger(state)


@pytest.mark.parametrize("cursor", ["c1:20", "c1:p-1", "c1:p4", "c1:ptrue", "c1:p1.0"])
def test_short_cursor_rejects_old_offsets_and_invalid_single_library_pages(repo, cursor):
    retriever, _ = _retriever(repo)
    state = _state()
    decision = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, decision)
    retriever._action_rank_concepts(state, replace(decision, rank_concepts_cursor=cursor))
    assert len(retriever.concept_ranking.calls) == 1
    assert state.trace[-1].detail["reason"] == "rank_cursor_invalid"


def test_short_cursor_parameters_changed_reports_stale_without_reading(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    retriever._action_rank_concepts(state, ReflectDecision(rank_concepts_query="主题"))
    retriever._action_rank_concepts(state, ReflectDecision(rank_concepts_query="different", rank_concepts_cursor="c1:p1"))
    assert len(retriever.concept_ranking.calls) == 1
    assert state.trace[-1].detail["reason"] == "rank_cursor_stale"


def test_short_cursor_participant_fingerprint_changed_reports_stale(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    decision = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, decision)
    retriever.concept_ranking.error = RankCursorError("changed participant fingerprint")
    retriever._action_rank_concepts(state, replace(decision, rank_concepts_cursor="c1:p1"))
    assert state.trace[-1].detail["reason"] == "rank_cursor_stale"


def test_whole_call_error_is_a_failure_outcome_and_later_success_replaces_it(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    retriever.concept_ranking.error = RuntimeError("participants unreadable")
    decision = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, decision)
    assert len(state.rankings) == 1
    assert state.rankings[0].computation.libraries[0].coverage.reason == "rank_failed"
    assert state.rankings[0].last_page_rows == ()
    retriever.concept_ranking.error = None
    retriever._action_rank_concepts(state, decision)
    assert len(state.rankings) == len(state.rank_chains) == 1
    assert state.rankings[0].fingerprint == "fingerprint"
    assert state.rankings[0].computation.libraries[0].coverage.status == "ok"
    assert state.rank_chains["fingerprint"].chain_id == "c1"


def test_later_failure_replaces_same_chain_success_and_preserves_handles(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    decision = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, decision)
    handles = dict(state.rank_handles)
    delivered_rows = state.rankings[0].last_page_rows
    delivered_pages = state.rankings[0].successful_pages
    retriever.concept_ranking.error = RuntimeError("digest read failed")
    retriever._action_rank_concepts(state, decision)
    assert len(state.rankings) == 1
    assert state.rankings[0].last_page_rows == delivered_rows
    assert state.rankings[0].successful_pages == delivered_pages
    assert state.rankings[0].computation.libraries[0].coverage.reason == "rank_failed"
    assert state.rank_handles == handles


def test_page_timeout_retains_delivery_and_retry_replaces_only_latest_failure(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    decision = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, decision)
    delivered = state.rankings[0].successful_pages
    original_rank = retriever.concept_ranking.rank
    first = delivered[0]
    failed = replace(first.computation, libraries=(LibraryRanking(
        replace(first.computation.libraries[0].coverage, status="unavailable",
                reason="recount_budget_exhausted", exact=False), ()),))
    retriever.concept_ranking.rank = lambda *_args, **_kwargs: ConceptRankPage(failed, 1, 20, "")
    retriever._action_rank_concepts(state, replace(decision, rank_concepts_cursor="c1:p1"))
    ranked = state.rankings[0]
    assert ranked.computation.libraries[0].coverage.reason == "recount_budget_exhausted"
    assert ranked.successful_pages == delivered
    assert ranked.fetched_pages == (0,)
    assert ranked.last_page_rows == first.page_rows()
    assert state.rank_chains["fingerprint"].last_page.page_number == 1

    retriever.concept_ranking.rank = original_rank
    retriever._action_rank_concepts(state, replace(decision, rank_concepts_cursor="c1:p1"))
    ranked = state.rankings[0]
    assert ranked.computation.libraries[0].coverage.status == "ok"
    assert ranked.fetched_pages == (0, 1)
    assert ranked.successful_pages[0] is first
    assert ranked.successful_pages[-1].page_number == 1
    assert ranked.last_page_rows == ranked.successful_pages[-1].page_rows()


def test_successful_page_snapshots_keep_delivered_rows_when_recovery_changes_quota(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    decision = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, decision)
    first = state.rankings[0].successful_pages[0]
    original = first.computation.libraries[0]
    recovered = LibraryRanking(replace(original.coverage, notebook_id="other"), tuple(
        replace(row, notebook_id="other") for row in original.rows))
    computation = replace(first.computation, libraries=(original, recovered))
    second = ConceptRankPage(computation, 1, 20, "next")
    retriever.concept_ranking.rank = lambda *_args, **_kwargs: second
    retriever._action_rank_concepts(state, replace(decision, rank_concepts_cursor="c1:p1"))
    ranked = state.rankings[0]
    assert ranked.successful_pages == (first, second)
    assert len(ranked.successful_pages[0].page_rows()) == 20
    assert all(row.notebook_id == "nb" for row in ranked.successful_pages[0].page_rows())
    assert len([row for row in second.page_rows() if row.notebook_id == "nb"]) == 10
    assert ranked.last_page_rows == second.page_rows()


def test_successful_empty_page_replaces_inline_page_without_dropping_earlier_card_pages(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    decision = ReflectDecision(rank_concepts_query="主题")
    retriever._action_rank_concepts(state, decision)
    first = state.rankings[0].successful_pages[0]
    empty = ConceptRankPage(first.computation, 2, 20, "")
    retriever.concept_ranking.rank = lambda *_args, **_kwargs: empty
    retriever._action_rank_concepts(state, replace(decision, rank_concepts_cursor="c1:p2"))
    assert state.rankings[0].successful_pages == (first, empty)
    assert state.rankings[0].last_page_rows == ()
    assert state.rankings[0].fetched_pages == (0, 2)


def test_mixed_retry_of_same_page_retains_other_library_successful_delivery(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    decision = ReflectDecision(rank_concepts_query="主题")
    original = _page().computation
    first_library = original.libraries[0]
    other_library = LibraryRanking(replace(first_library.coverage, notebook_id="other"), tuple(
        replace(row, notebook_id="other") for row in first_library.rows))
    first = ConceptRankPage(replace(original, libraries=(first_library, other_library)), 0, 20, "next")
    failed_library = LibraryRanking(replace(first_library.coverage, status="unavailable",
                                           reason="recount_budget_exhausted", exact=False), ())
    second = ConceptRankPage(replace(original, libraries=(failed_library, other_library)), 0, 20, "next")
    replies = iter((first, second))
    retriever.concept_ranking.rank = lambda *_args, **_kwargs: next(replies)
    retriever._action_rank_concepts(state, decision)
    delivered_first_library = tuple(row for row in first.page_rows() if row.notebook_id == "nb")
    retriever._action_rank_concepts(state, decision)
    ranked = state.rankings[0]
    assert ranked.fetched_pages == (0,)
    assert ranked.successful_pages == (first, second)
    assert state.rank_chains["fingerprint"].pages == {0: second}
    assert tuple(row for row in ranked.successful_pages[0].page_rows()
                 if row.notebook_id == "nb") == delivered_first_library
    assert ranked.computation.libraries[0].coverage.reason == "recount_budget_exhausted"


def test_no_more_than_four_request_chains_even_when_calls_fail(repo):
    retriever, _ = _retriever(repo)
    state = _state()
    retriever.concept_ranking.error = RuntimeError("participants unreadable")
    for index in range(5):
        retriever._action_rank_concepts(state, ReflectDecision(rank_concepts_query=f"主题{index}"))
    assert len(state.rankings) == len(state.rank_chains) == 4
    assert len(retriever.concept_ranking.calls) == 4
    assert state.trace[-1].detail["reason"] == "rank_concepts_unavailable"

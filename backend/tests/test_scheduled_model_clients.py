from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core.config import Settings
from app.core.event_logging import get_log_owner, reset_log_owner, set_log_owner
from app.services.cancellation import AskCancelled
from app.services.kg.run_control import (
    KgExtractionRunControl,
    TaskScopedKgClient,
    probe_kg_model,
)
from app.services import model_provider as provider_mod
from app.services.model_registry import ModelServiceDefinition, SystemModelServiceRegistry
from app.services.model_work import ModelPriority, model_work_scope

RuntimeModelProvider = provider_mod.RuntimeModelProvider

# Every cross-thread rendezvous below is bounded only so a deadlock fails
# instead of hanging the suite.  None of these bounds asserts latency: what the
# tests prove is ordering -- an observation lands before its release event is
# set, a completion resolves before the caller-side resolution is unblocked --
# and those assertions hold no matter how long the scheduler takes.  Keeping
# the bound far above any healthy timing is what stops a loaded runner from
# reddening a green test.
_RENDEZVOUS_TIMEOUT_SECONDS = 30.0


class _EventLog:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emit(self, event: dict) -> None:
        self.events.append(event)


def _service(
    service_id: str, kind: str, maximum: int = 2, *, model: str = ""
) -> ModelServiceDefinition:
    return ModelServiceDefinition(
        id=service_id,
        display_name=f"安全服务-{service_id}",
        kind=kind,
        protocol="openai",
        base_url=f"https://{service_id}.example/v1",
        model=model or f"safe-{service_id}",
        api_key_env=f"{service_id.upper()}_KEY",
        api_key="sk-private",
        max_concurrency=maximum,
        fingerprint=f"fp-{service_id}",
        context_window_tokens=1048576 if kind == "chat" else None,
        max_output_tokens=131072 if kind == "chat" else None,
    )


_REPORT_WORKLOADS = (
    "report_outline", "report_sufficiency", "report_section", "report_summary",
)


def _registry(
    *,
    maximum: int = 2,
    chat_model: str = "",
    thinking_modes=None,
    bind_reasoning: bool = False,
    bind_report: bool = False,
) -> SystemModelServiceRegistry:
    services = {
        "chat": _service("chat", "chat", maximum, model=chat_model),
        "embed": _service("embed", "embedding", maximum),
        "rerank": _service("rerank", "rerank", maximum),
    }
    bindings = {
        "ask_answer": "chat",
        "query_rewrite": "chat",
        "kg_extract": "chat",
        "kg_glean": "chat",
        "kg_refine": "chat",
        "retrieval_query_embedding": "embed",
        "retrieval_rerank": "rerank",
    }
    if bind_reasoning:
        bindings["reasoning_agent"] = "chat"
    if bind_report:
        bindings.update(dict.fromkeys(_REPORT_WORKLOADS, "chat"))
    return SystemModelServiceRegistry(
        services, bindings, thinking_modes
    )


def test_any_chat_model_uses_workload_thinking_defaults():
    raw = _Chat()
    provider = _provider(
        registry=_registry(chat_model="gateway-model-alias", bind_reasoning=True),
        chat=raw,
    )
    try:
        for workload_id in ("kg_extract", "kg_glean", "kg_refine"):
            provider.chat(workload_id).chat_json([], "{}")
        provider.chat("query_rewrite").chat_json([], "{}")
        provider.chat("ask_answer").chat_json([], "{}")
        provider.chat("reasoning_agent").chat_json([], "{}")
    finally:
        provider.close()

    assert [
        call["kwargs"].get("thinking_mode") for call in raw.calls
    ] == [
        "disabled", "disabled", "disabled", "disabled", "enabled", "enabled",
    ]


def test_workload_thinking_configuration_overrides_the_default():
    raw = _Chat()
    provider = _provider(
        registry=_registry(
            chat_model="gateway-model-alias",
            thinking_modes={
                "ask_answer": "disabled",
                "reasoning_agent": "provider_default",
            },
            bind_reasoning=True,
        ),
        chat=raw,
    )
    try:
        provider.chat("ask_answer").chat_json([], "{}")
        provider.chat("reasoning_agent").chat_json([], "{}")
    finally:
        provider.close()

    assert [
        call["kwargs"].get("thinking_mode") for call in raw.calls
    ] == [
        "disabled", None,
    ]


def test_generic_chat_model_receives_configured_thinking_mode():
    raw = _Chat()
    provider = _provider(chat=raw)
    try:
        provider.chat("kg_extract").chat_json([], "{}")
    finally:
        provider.close()

    assert raw.calls[0]["kwargs"].get("thinking_mode") == "disabled"


def test_kg_availability_probe_forces_thinking_off_through_scheduler():
    raw = _Chat()
    provider = _provider(
        registry=_registry(
            chat_model="gateway-model-alias",
            thinking_modes={"kg_extract": "enabled"},
        ),
        chat=raw,
    )
    control = KgExtractionRunControl("job-probe")
    client = TaskScopedKgClient(
        provider.chat("kg_extract"),
        Settings(_env_file=None),
        control,
    )
    try:
        probe_kg_model(client)
    finally:
        provider.close()

    assert raw.calls[0]["kwargs"]["thinking_mode"] == "disabled"


class _Chat:
    configured = True

    def __init__(self, result: str = '{"ok": true}') -> None:
        self.model = "raw-private-model"
        self.result = result
        self.calls: list[dict] = []

    def chat_json(self, messages, response_schema_hint, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        return self.result


class _Embedder:
    configured = True
    dim = 3

    def embed_texts(self, texts):
        return [[float(i), 1.0, 2.0] for i, _ in enumerate(texts)]

    def embed_query(self, text):
        return [3.0, 2.0, 1.0]


class _Reranker:
    configured = True
    max_docs = 1

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active = 0
        self.maximum_active = 0

    def _rerank_batch(self, query, documents):
        with self._lock:
            self.active += 1
            self.maximum_active = max(self.maximum_active, self.active)
        time.sleep(0.03)
        with self._lock:
            self.active -= 1
        return [{"index": 0, "relevance_score": float(ord(documents[0][0]))}]


def _provider(
    *, registry=None, chat=None, embedder=None, reranker=None, events=None,
    observation_sink=None, malformed_response_sink=None,
):
    raw_chat = chat or _Chat()
    raw_embedder = embedder or _Embedder()
    raw_reranker = reranker or _Reranker()
    return RuntimeModelProvider(
        Settings(_env_file=None, event_log_enabled=False, llm_log_enabled=False),
        events or _EventLog(),
        registry=registry or _registry(),
        chat_factory=lambda _service: raw_chat,
        embedding_factory=lambda _service: raw_embedder,
        rerank_factory=lambda _service: raw_reranker,
        observation_sink=observation_sink,
        malformed_response_sink=malformed_response_sink,
    )


def test_kind_mismatch_fails_before_constructing_or_calling_transport():
    chat_factory_calls = []
    provider = RuntimeModelProvider(
        Settings(_env_file=None, event_log_enabled=False, llm_log_enabled=False),
        _EventLog(),
        registry=_registry(),
        chat_factory=lambda service: chat_factory_calls.append(service.id) or _Chat(),
    )
    try:
        with pytest.raises(ValueError, match="kind"):
            provider.chat("retrieval_query_embedding")
        assert chat_factory_calls == []
    finally:
        provider.close()


def test_unbound_workloads_are_deterministically_offline_and_plan_one_worker():
    provider = _provider()
    try:
        client = provider.chat("reasoning_agent")
        assert not client.configured
        assert provider.configured("reasoning_agent") is False
        assert provider.parallelism("reasoning_agent") == 1

        offline_embedder = provider.embedding("source_element_embedding")
        assert offline_embedder.configured is False
        assert offline_embedder.embed_query("same") == offline_embedder.embed_query("same")
        assert provider.parallelism("source_element_embedding") == 1
    finally:
        provider.close()


def test_raw_and_queued_chat_cancellation_preserve_ask_cancelled():
    events = _EventLog()

    class CancellingChat(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            raise AskCancelled()

    provider = _provider(chat=CancellingChat(), events=events)
    try:
        with pytest.raises(AskCancelled):
            provider.chat("ask_answer").chat_json([], "{}")
        assert events.events[-1]["status"] == "cancelled"
        assert events.events[-1]["retry_outcome"] == "cancelled"
    finally:
        provider.close()

    entered = threading.Event()
    release = threading.Event()

    class BlockingChat(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            entered.set()
            assert release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
            return self.result

    events = _EventLog()
    provider = _provider(registry=_registry(maximum=1), chat=BlockingChat(), events=events)
    executor = ThreadPoolExecutor(max_workers=2)
    try:
        client = provider.chat("ask_answer")
        active = executor.submit(client.chat_json, [], "{}")
        assert entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        cancelled = threading.Event()
        queued = executor.submit(client.chat_json, [], "{}", cancel_event=cancelled)
        cancelled.set()
        with pytest.raises(AskCancelled):
            queued.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS)
        assert events.events[-1]["status"] == "cancelled"
        release.set()
        assert active.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS) == '{"ok": true}'
    finally:
        release.set()
        provider.close()
        executor.shutdown()


def test_each_submission_copies_the_current_log_owner_context():
    owners = []

    class OwnerChat(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            owners.append(get_log_owner())
            return self.result

    provider = _provider(chat=OwnerChat())
    try:
        for owner in ("user-1111111111", "user-2222222222"):
            token = set_log_owner(owner)
            try:
                provider.chat("ask_answer").chat_json([], "{}")
            finally:
                reset_log_owner(token)
        assert owners == ["user-1111111111", "user-2222222222"]
    finally:
        provider.close()


def test_bound_workloads_share_one_raw_client_and_scheduler_per_service():
    raw = _Chat()
    constructed = []
    provider = RuntimeModelProvider(
        Settings(_env_file=None, event_log_enabled=False, llm_log_enabled=False),
        _EventLog(),
        registry=_registry(maximum=3),
        chat_factory=lambda service: constructed.append(service.id) or raw,
    )
    try:
        first = provider.chat("ask_answer")
        second = provider.chat("query_rewrite")
        assert json.loads(first.chat_json([], "{}")) == {"ok": True}
        assert json.loads(second.chat_json([], "{}")) == {"ok": True}
        assert constructed == ["chat"]
        assert provider.parallelism("ask_answer") == 3
        assert provider.scheduler_snapshot("chat").maximum == 3
    finally:
        provider.close()


def test_scheduled_chat_forwards_response_validator_to_raw_client():
    raw = _Chat('{"nodes": [], "edges": []}')
    provider = _provider(chat=raw)

    def validator(content: str) -> bool:
        return content.startswith('{"nodes"')

    try:
        assert provider.chat("ask_answer").chat_json(
            [], "{}", response_validator=validator
        ) == raw.result
        assert raw.calls[-1]["kwargs"]["response_validator"] is validator
    finally:
        provider.close()


class _StrictChat(_Chat):
    """A physical client pinned to the port signature -- no ``**kwargs``.

    That is the realistic shape of a plugin-bound transport or an older
    in-tree client: it never saw ``call_stats``, so being handed one is a
    ``TypeError``, not a silently ignored keyword.  The ``_Chat`` double this
    file uses everywhere else swallows anything, which is exactly why that one
    cannot catch a hop that forwards unconditionally.
    """

    def chat_json(
        self, messages, response_schema_hint, *, timeout=None,
        max_retries=None, temperature=1.0, top_p=1.0, max_tokens=None,
        cancel_event=None, bypass_cache=False, response_validator=None,
        thinking_mode=None,
    ):
        self.calls.append({"messages": messages, "kwargs": {}})
        return self.result


def test_call_stats_is_not_forwarded_to_a_client_that_does_not_declare_it():
    """Every hop must declare ``supports_call_stats``, not just the caller.

    ``ScheduledJsonChatClient`` declares it because it *forwards* the sink, but
    the client behind ``runtime.raw`` is duck-typed.  Forwarding on the
    caller's say-so alone turns a working reflect call into a provider error on
    every deployment whose transport predates the out-parameter.  An undeclared
    client just leaves the sink empty -- the "finish_reason unknown" branch
    every consumer already handles.

    Mutation: drop the ``getattr(runtime.raw, "supports_call_stats", False)``
    guard and this raises ``TypeError`` inside the scheduled call.
    """
    raw = _StrictChat()
    provider = _provider(chat=raw)
    stats: dict = {}
    try:
        assert provider.chat("ask_answer").chat_json(
            [], "{}", call_stats=stats) == raw.result
    finally:
        provider.close()
    assert stats == {}


def test_call_stats_is_forwarded_to_a_client_that_declares_it():
    """The other half of the closed set: a declaring client still gets it.

    Without this one the guard above could be "never forward" and nothing would
    go red, which would silently kill the budget-exhausted retry on the
    production transport.
    """
    class _StatsChat(_Chat):
        supports_call_stats = True

        def chat_json(self, messages, response_schema_hint, **kwargs):
            sink = kwargs.get("call_stats")
            if sink is not None:
                sink["finish_reason"] = "length"
            return super().chat_json(messages, response_schema_hint, **kwargs)

    raw = _StatsChat()
    provider = _provider(chat=raw)
    stats: dict = {}
    try:
        assert provider.chat("ask_answer").chat_json(
            [], "{}", call_stats=stats) == raw.result
    finally:
        provider.close()
    assert raw.calls[-1]["kwargs"]["call_stats"] is stats
    assert stats == {"finish_reason": "length"}


def test_ask_contract_failure_archives_the_exact_request_and_response():
    # A reply naming none of the hint's fields is the one shape-level
    # contract failure the boundary still rejects (field-level drift is
    # delivered and logged instead; see test_model_json_repair).
    rejected = '{"conclusion":"no answer field at all"}'
    records = []
    provider = _provider(
        chat=_Chat(rejected), malformed_response_sink=records.append
    )
    messages = [{"role": "user", "content": "完整模型请求"}]
    try:
        with model_work_scope(
            priority=ModelPriority.INTERACTIVE,
            parent_id="ask-job-1",
            actor_id="user-1",
            notebook_id="nb-1",
            question="用户原始提问",
        ):
            with pytest.raises(provider_mod.ModelInvocationError) as caught:
                provider.chat("ask_answer").chat_json(
                    messages, '{"answer":"","grounded":true}'
                )
    finally:
        provider.close()

    assert caught.value.code == "malformed_response"
    # The typed error carries WHY, in the same closed vocabulary the archive
    # records, so the Ask banner can name the phenomenon.
    assert caught.value.detail == "missing_expected_key"
    [record] = records
    assert record.actor_id == "user-1"
    assert record.notebook_id == "nb-1"
    assert record.parent_id == "ask-job-1"
    assert record.question == "用户原始提问"
    assert record.messages == tuple(messages)
    assert record.response == rejected
    assert record.reason == "missing_expected_key"
    assert record.failure_kind == "schema_mismatch"
    assert record.model_area == "ask"
    assert record.workload_label == "问答回答"


def test_unscoped_contract_failure_is_still_archived_and_classified():
    records = []
    provider = _provider(
        chat=_Chat("not-json"), malformed_response_sink=records.append
    )
    try:
        with pytest.raises(provider_mod.ModelInvocationError):
            provider.chat("ask_answer").chat_json(
                [{"role": "user", "content": "background content"}],
                '{"answer":""}',
            )
    finally:
        provider.close()

    [record] = records
    assert record.notebook_id == ""
    assert record.actor_id == "system"
    assert record.question == "background content"
    assert record.model_area == "ask"
    assert record.failure_kind == "invalid_json"


def test_shared_workload_failure_uses_report_execution_area():
    records = []
    provider = _provider(
        chat=_Chat("not-json"), malformed_response_sink=records.append
    )
    try:
        with model_work_scope(
            priority=ModelPriority.REPORT,
            parent_id="report-1",
            notebook_id="nb-1",
        ):
            with pytest.raises(provider_mod.ModelInvocationError):
                provider.chat("query_rewrite").chat_json(
                    [{"role": "user", "content": "report query"}],
                    '{"queries":[]}',
                )
    finally:
        provider.close()

    [record] = records
    assert record.workload_id == "query_rewrite"
    assert record.model_area == "report"
    assert record.parent_id == "report-1"


def test_embedding_calls_are_scheduled_and_bound_to_service_capacity():
    provider = _provider(registry=_registry(maximum=4))
    try:
        embedder = provider.embedding("retrieval_query_embedding")
        assert embedder.configured
        assert embedder.embed_query("q") == [3.0, 2.0, 1.0]
        assert embedder.embed_texts(["a", "b"])[1] == [1.0, 1.0, 2.0]
        assert provider.parallelism("retrieval_query_embedding") == 4
    finally:
        provider.close()


@pytest.mark.parametrize("payload", ["", "[]", "not-json", "null"])
def test_chat_rejects_empty_or_non_object_success_with_safe_support_metadata(payload):
    events = _EventLog()
    provider = _provider(chat=_Chat(payload), events=events)
    try:
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            provider.chat("ask_answer").chat_json(
                [{"role": "user", "content": "PRIVATE PROMPT"}], "{}"
            )

        error = caught.value
        assert error.code == "malformed_response"
        assert error.service_id == "chat"
        assert error.service_name == "安全服务-chat"
        assert error.workload_id == "ask_answer"
        assert error.workload_label == "问答回答"
        assert error.model == "safe-chat"
        assert error.support_id.startswith("mdl-")
        serialized = json.dumps(events.events, ensure_ascii=False)
        assert "PRIVATE PROMPT" not in serialized
        assert "sk-private" not in serialized
        assert "https://" not in serialized
    finally:
        provider.close()


def test_approved_chat_workload_repairs_complete_json_syntax_faults():
    events = _EventLog()
    provider = _provider(
        chat=_Chat('{answer: "Recovered [k1]", grounded: true}'), events=events
    )
    try:
        raw = provider.chat("ask_answer").chat_json(
            [{"role": "user", "content": "q"}],
            '{"answer":"","grounded":true}',
        )

        assert json.loads(raw) == {
            "answer": "Recovered [k1]",
            "grounded": True,
        }
        repair = next(
            event for event in events.events
            if event.get("kind") == "model_json_repair"
        )
        assert repair["status"] == "repaired"
        assert repair["workload_id"] == "ask_answer"
        assert repair["support_id"].startswith("mdl-")
        assert "Recovered" not in json.dumps(repair)
    finally:
        provider.close()


def test_shadow_mode_observes_repair_but_keeps_strict_failure():
    events = _EventLog()
    provider = RuntimeModelProvider(
        Settings(
            _env_file=None,
            event_log_enabled=False,
            llm_log_enabled=False,
            model_json_repair_mode="shadow",
        ),
        events,
        registry=_registry(),
        chat_factory=lambda _service: _Chat('{answer: "x", grounded: true}'),
    )
    try:
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            provider.chat("ask_answer").chat_json(
                [], '{"answer":"","grounded":true}'
            )

        assert caught.value.code == "malformed_response"
        repair = next(
            event for event in events.events
            if event.get("kind") == "model_json_repair"
        )
        assert repair["status"] == "repairable"
    finally:
        provider.close()


def test_every_workload_drops_stray_closers_after_a_complete_object():
    # query_rewrite is not a repair workload, and the trailer is not a
    # repair: a complete object followed by an extra ``"}`` (the 2026-09-29
    # report-section reply) is delivered as the object itself.
    obj = '{"query":"改写后的问题"}'
    events = _EventLog()
    provider = _provider(chat=_Chat(obj + '"}'), events=events)
    try:
        raw = provider.chat("query_rewrite").chat_json(
            [{"role": "user", "content": "q"}], '{"query":""}'
        )

        assert raw == obj
        [trimmed] = [
            event for event in events.events
            if event.get("kind") == "model_json_repair"
        ]
        assert trimmed["status"] == "trimmed"
        assert trimmed["reason"] == "trailing_data"
        assert trimmed["workload_id"] == "query_rewrite"
        assert "改写" not in json.dumps(trimmed, ensure_ascii=False)
    finally:
        provider.close()


def test_every_workload_reads_stray_backslashes_literally():
    # query_rewrite is not a repair workload, and reading ``50\%`` as the
    # characters written is not a repair: the reply is delivered instead of
    # failing ``invalid_json`` (report sections and every other strict
    # workload take the same path).
    bs = "\\"
    events = _EventLog()
    provider = _provider(
        chat=_Chat('{"query":"增益 50' + bs + '% ' + bs + 'mathrm{dB}"}'),
        events=events,
    )
    try:
        raw = provider.chat("query_rewrite").chat_json(
            [{"role": "user", "content": "q"}], '{"query":""}'
        )

        assert json.loads(raw) == {
            "query": "增益 50" + bs + "% " + bs + "mathrm{dB}"
        }
        [escaped] = [
            event for event in events.events
            if event.get("kind") == "model_json_repair"
        ]
        assert escaped["status"] == "escaped"
        assert escaped["reason"] == "stray_backslash"
        assert escaped["workload_id"] == "query_rewrite"
        assert "增益" not in json.dumps(escaped, ensure_ascii=False)
    finally:
        provider.close()


def test_every_workload_reads_a_duplicated_opening_as_the_object_written():
    # DeepSeek-V4-Flash, 2026-10-09: ``{"{"answer": ...}``. query_rewrite is
    # not a repair workload and dropping the duplicated opening is not a
    # repair; a stray backslash inside is read after the prefix and both
    # absorptions are reported.
    bs = "\\"
    obj = '{"query":"增益 50' + bs + '%"}'
    events = _EventLog()
    provider = _provider(chat=_Chat('{"' + obj), events=events)
    try:
        raw = provider.chat("query_rewrite").chat_json(
            [{"role": "user", "content": "q"}], '{"query":""}'
        )

        assert json.loads(raw) == {"query": "增益 50" + bs + "%"}
        repairs = [
            (event["status"], event["reason"])
            for event in events.events
            if event.get("kind") == "model_json_repair"
        ]
        assert sorted(repairs) == [
            ("escaped", "stray_backslash"), ("trimmed", "duplicated_open"),
        ]
        assert "增益" not in json.dumps(events.events, ensure_ascii=False)
    finally:
        provider.close()


def test_every_workload_reads_a_restarted_reply_with_inner_quotes_and_newlines():
    # DeepSeek-V4-Flash, 2026-10-14: ``{"answer{"answer":…`` -- a restart
    # after a longer fragment than ``{"``. Inside the restarted object, a raw
    # newline and an unescaped quote pair each have one reading; all three
    # absorptions are reported, none of them with the reply text.
    events = _EventLog()
    provider = _provider(
        chat=_Chat('{"query{"query":"所谓"恒流"模式\n第二行"}'), events=events,
    )
    try:
        raw = provider.chat("query_rewrite").chat_json(
            [{"role": "user", "content": "q"}], '{"query":""}'
        )

        assert json.loads(raw) == {"query": '所谓"恒流"模式\n第二行'}
        repairs = [
            (event["status"], event["reason"])
            for event in events.events
            if event.get("kind") == "model_json_repair"
        ]
        assert sorted(repairs) == [
            ("escaped", "control_char"),
            ("escaped", "inner_quote"),
            ("trimmed", "duplicated_open"),
        ]
        assert "恒流" not in json.dumps(events.events, ensure_ascii=False)
    finally:
        provider.close()


@pytest.mark.parametrize(
    ("workload", "raw", "schema", "expected"),
    [
        (
            "report_section",
            '{"markdown": "正文 [k1]。" "grounded": true,}',
            '{"markdown":"","grounded":true}',
            {"markdown": "正文 [k1]。", "grounded": True},
        ),
        (
            "report_outline",
            '{"sections": [{"title": "一", "scope": "a"} {"title": "二", "scope": "b"}]}',
            '{"sections":[{"title":"","scope":""}]}',
            {"sections": [
                {"title": "一", "scope": "a"}, {"title": "二", "scope": "b"},
            ]},
        ),
        (
            "report_sufficiency",
            "{verdicts: [{title: '一', sufficiency: '充足'}]}",
            '{"verdicts":[{"title":"","sufficiency":""}]}',
            {"verdicts": [{"title": "一", "sufficiency": "充足"}]},
        ),
        (
            "report_summary",
            '{"summary": "总结 [k1]。", "coverage": [],}',
            '{"summary":"","coverage":[]}',
            {"summary": "总结 [k1]。", "coverage": []},
        ),
    ],
)
def test_deep_report_workloads_repair_complete_json_syntax_faults(
    workload, raw, schema, expected,
):
    events = _EventLog()
    provider = _provider(
        registry=_registry(bind_report=True), chat=_Chat(raw), events=events,
    )
    try:
        delivered = provider.chat(workload).chat_json([], schema)

        assert json.loads(delivered) == expected
        repair = next(
            event for event in events.events
            if event.get("kind") == "model_json_repair"
        )
        assert repair["status"] == "repaired"
        assert repair["workload_id"] == workload
    finally:
        provider.close()


def test_deep_report_repair_never_shortens_a_section_body():
    provider = _provider(
        registry=_registry(bind_report=True),
        chat=_Chat(
            '{"markdown": "第一段 [k1]。" "第二段 [k2]。", "grounded": true}'
        ),
    )
    try:
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            provider.chat("report_section").chat_json(
                [], '{"markdown":"","grounded":true}'
            )

        assert caught.value.code == "malformed_response"
    finally:
        provider.close()


def test_unapproved_workload_remains_strict_when_repair_is_on():
    provider = _provider(chat=_Chat('{query: "q"}'))
    try:
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            provider.chat("query_rewrite").chat_json([], '{"query":""}')

        assert caught.value.code == "malformed_response"
    finally:
        provider.close()


def test_json_repair_observability_failure_does_not_reject_repaired_response():
    class FailingEventLog(_EventLog):
        def emit(self, event: dict) -> None:
            raise OSError("diagnostic sink unavailable")

    provider = _provider(
        chat=_Chat('{answer: "kept", grounded: false}'),
        events=FailingEventLog(),
    )
    try:
        content = provider.chat("ask_answer").chat_json(
            [], '{"answer":"","grounded":true}'
        )
        assert json.loads(content) == {"answer": "kept", "grounded": False}
    finally:
        provider.close()


def test_upstream_failure_never_exposes_raw_exception_endpoint_or_key():
    class FailingChat(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            raise RuntimeError("https://private.example sk-private response body")

    provider = _provider(chat=FailingChat())
    try:
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            provider.chat("ask_answer").chat_json([], "{}")
        error = caught.value
        assert error.code == "provider_error"
        assert error.support_id.startswith("mdl-")
        assert "private" not in str(error)
        assert "https://" not in str(error)
        assert "sk-" not in str(error)
    finally:
        provider.close()


def test_raw_retry_loop_remains_inside_one_scheduler_slot():
    class RetryingChat(_Chat):
        def __init__(self) -> None:
            super().__init__()
            self.lock = threading.Lock()
            self.active = 0
            self.maximum_active = 0

        def chat_json(self, messages, response_schema_hint, **kwargs):
            with self.lock:
                self.active += 1
                self.maximum_active = max(self.maximum_active, self.active)
            for _ in range(3):
                time.sleep(0.01)
            with self.lock:
                self.active -= 1
            return self.result

    raw = RetryingChat()
    provider = _provider(registry=_registry(maximum=1), chat=raw)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(provider.chat("ask_answer").chat_json, [], "{}")
                for _ in range(2)
            ]
            assert [future.result() for future in futures] == [raw.result, raw.result]
        assert raw.maximum_active == 1
    finally:
        provider.close()


def test_rerank_splits_are_separate_visible_scheduled_calls_and_merge_order():
    raw = _Reranker()
    provider = _provider(registry=_registry(maximum=2), reranker=raw)
    try:
        order = provider.rerank("retrieval_rerank").rerank("q", ["a", "c", "b"])
        assert order == [1, 2, 0]
        assert raw.maximum_active == 2
    finally:
        provider.close()


def test_rerank_uses_a_capacity_bounded_submission_window_for_many_batches():
    raw = _Reranker()
    provider = _provider(registry=_registry(maximum=2), reranker=raw)
    documents = list("abcdefghijklmnopqrst")
    try:
        order = provider.rerank("retrieval_rerank").rerank("q", documents)
        assert order == list(reversed(range(len(documents))))
        assert raw.maximum_active == 2
    finally:
        provider.close()


def test_malformed_rerank_rows_fall_back_with_typed_error_but_never_open_breaker():
    # Malformed rerank rows are model behavior, not provider availability —
    # classify_provider_failure returns IGNORED for MalformedModelResponse,
    # so repeated malformed rows must never trip TRANSIENT_THRESHOLD and
    # open the breaker (that would incorrectly deny unrelated in-flight
    # work). Each call still degrades to the typed fallback error.
    class MalformedReranker(_Reranker):
        def _rerank_batch(self, query, documents):
            return [{"index": "bad", "relevance_score": "not-a-number"}]

    errors = []
    provider = _provider(registry=_registry(maximum=1), reranker=MalformedReranker())
    try:
        client = provider.rerank("retrieval_rerank")
        for _ in range(3):
            assert client.rerank("q", ["a"], on_error=errors.append) == [0]
        assert [error.code for error in errors] == [
            "malformed_response",
            "malformed_response",
            "malformed_response",
        ]
        assert provider.scheduler_snapshot("rerank").breaker_state == "closed"
    finally:
        provider.close()


def test_close_rejects_new_work_but_drains_the_active_call():
    entered = threading.Event()
    release = threading.Event()

    class BlockingChat(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            entered.set()
            assert release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
            return self.result

    provider = _provider(registry=_registry(maximum=1), chat=BlockingChat())
    client = provider.chat("ask_answer")
    executor = ThreadPoolExecutor(max_workers=2)
    active = executor.submit(client.chat_json, [], "{}")
    assert entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
    closing = executor.submit(provider.close)
    deadline = time.monotonic() + _RENDEZVOUS_TIMEOUT_SECONDS
    while not closing.running():
        assert time.monotonic() < deadline
        time.sleep(0.005)
    with pytest.raises(provider_mod.ModelInvocationError) as caught:
        client.chat_json([], "{}")
    assert caught.value.code == "model_service_unavailable"
    release.set()
    assert active.result() == '{"ok": true}'
    closing.result()
    executor.shutdown()


def test_scheduler_event_has_safe_correlation_and_no_content_or_endpoint():
    events = _EventLog()
    provider = _provider(events=events)
    try:
        assert provider.chat("ask_answer").chat_json(
            [{"role": "user", "content": "PRIVATE PROMPT"}], "PRIVATE SCHEMA"
        )
        event = events.events[-1]
        assert event["kind"] == "model_scheduler"
        assert event["support_id"].startswith("mdl-")
        assert event["workload_id"] == "ask_answer"
        assert event["workload_label"] == "问答回答"
        assert event["service_id"] == "chat"
        assert event["service_name"] == "安全服务-chat"
        assert event["model"] == "safe-chat"
        assert event["actor_id"] == "system"
        assert "parent_id" in event
        assert event["queue_latency_ms"] >= 0
        assert event["execution_latency_ms"] >= 0
        assert event["retry_outcome"] == "succeeded"
        assert "breaker_transition" in event
        serialized = json.dumps(event, ensure_ascii=False)
        assert "PRIVATE" not in serialized
        assert "sk-private" not in serialized
        assert "https://" not in serialized
    finally:
        provider.close()


def test_probe_uses_the_named_service_scheduler_and_returns_safe_observation():
    raw = _Chat()
    provider = _provider(chat=raw)
    try:
        observation = provider.probe("chat", actor_id="admin", allow_half_open=True)
        assert observation.service_id == "chat"
        assert observation.config_fingerprint == "fp-chat"
        assert observation.status == "ok"
        assert observation.code == "ok"
        assert observation.trigger == "manual_test"
        assert observation.support_id.startswith("mdl-")
        assert observation.latency_ms >= 0
        assert observation.occurred_at.endswith("+00:00")
        assert raw.calls[0]["kwargs"] == {
            "max_retries": 0,
            "bypass_cache": True,
            "thinking_mode": "disabled",
        }
    finally:
        provider.close()


def test_probe_supports_unbound_service_without_product_workload_attribution():
    service = _service("spare", "chat", 1)
    events = _EventLog()
    provider = RuntimeModelProvider(
        Settings(_env_file=None, event_log_enabled=False, llm_log_enabled=False),
        events,
        registry=SystemModelServiceRegistry({"spare": service}, {}),
        chat_factory=lambda _service: _Chat(),
    )
    try:
        observation = provider.probe("spare", actor_id="admin", allow_half_open=False)
        assert observation.status == "ok"
        event = events.events[-1]
        assert event["workload_id"] == "service_probe"
        assert event["workload_label"] == "模型服务测试"
        assert event["service_id"] == "spare"
    finally:
        provider.close()


def test_provider_observation_persistence_cannot_delay_or_replace_failure():
    observer_entered = threading.Event()
    observer_release = threading.Event()

    class FailingChat(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            raise TimeoutError("private upstream endpoint timed out")

    def blocking_observer(_observation):
        observer_entered.set()
        assert observer_release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        raise RuntimeError("sqlite observation write failed")

    provider = _provider(chat=FailingChat(), observation_sink=blocking_observer)
    try:
        started = time.perf_counter()
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            provider.chat("ask_answer").chat_json([], "{}")
        elapsed = time.perf_counter() - started
        assert caught.value.code == "provider_unavailable"
        assert elapsed < 0.5
        assert observer_entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
    finally:
        observer_release.set()
        provider.close()


def test_provider_emits_failure_then_one_recovery_but_not_ordinary_success():
    observations = []
    observed = threading.Event()

    class FlakyChat(_Chat):
        def __init__(self):
            super().__init__()
            self.remaining_failures = 1

        def chat_json(self, messages, response_schema_hint, **kwargs):
            if self.remaining_failures:
                self.remaining_failures -= 1
                raise TimeoutError("private timeout")
            return super().chat_json(messages, response_schema_hint, **kwargs)

    def observer(value):
        observations.append(value)
        if len(observations) >= 2:
            observed.set()

    provider = _provider(chat=FlakyChat(), observation_sink=observer)
    try:
        with pytest.raises(provider_mod.ModelInvocationError):
            provider.chat("ask_answer").chat_json([], "{}")
        assert provider.chat("ask_answer").chat_json([], "{}") == '{"ok": true}'
        assert provider.chat("ask_answer").chat_json([], "{}") == '{"ok": true}'
        assert observed.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        assert [(item.status, item.trigger) for item in observations] == [
            ("error", "observed_failure"),
            ("ok", "recovery_probe"),
        ]
        assert {item.service_id for item in observations} == {"chat"}
        assert {item.config_fingerprint for item in observations} == {"fp-chat"}
    finally:
        provider.close()


def test_ignored_programming_error_does_not_arm_or_emit_recovery():
    observations = []

    class InvalidThenSuccessfulChat(_Chat):
        def __init__(self):
            super().__init__()
            self.first = True

        def chat_json(self, messages, response_schema_hint, **kwargs):
            if self.first:
                self.first = False
                raise ValueError("local programming error")
            return super().chat_json(messages, response_schema_hint, **kwargs)

    provider = _provider(
        chat=InvalidThenSuccessfulChat(), observation_sink=observations.append
    )
    client = provider.chat("ask_answer")
    with pytest.raises(provider_mod.ModelInvocationError):
        client.chat_json([], "{}")
    assert client.chat_json([], "{}") == '{"ok": true}'
    provider.close()

    assert observations == []


def test_transient_provider_failure_emits_one_failure_and_one_recovery():
    observations = []
    observed = threading.Event()

    class FailingThenSuccessfulChat(_Chat):
        def __init__(self):
            super().__init__()
            self.first = True

        def chat_json(self, messages, response_schema_hint, **kwargs):
            if not self.first:
                return super().chat_json(messages, response_schema_hint, **kwargs)
            self.first = False
            raise TimeoutError("provider timeout")

    def observer(value):
        observations.append(value)
        if len(observations) == 2:
            observed.set()

    provider = _provider(
        chat=FailingThenSuccessfulChat(), observation_sink=observer
    )
    try:
        client = provider.chat("ask_answer")
        with pytest.raises(provider_mod.ModelInvocationError):
            client.chat_json([], "{}")
        assert client.chat_json([], "{}") == '{"ok": true}'
        assert observed.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        assert [(item.status, item.trigger) for item in observations] == [
            ("error", "observed_failure"),
            ("ok", "recovery_probe"),
        ]
    finally:
        provider.close()


def test_malformed_provider_response_is_observed_without_changing_health():
    # A malformed body (bad JSON here) is model behavior, not a provider
    # availability signal — classify_provider_failure returns IGNORED for it,
    # so it neither opens the breaker nor arms a recovery probe.  It is also
    # the most common real failure mode, and the "模型服务" panel is the only
    # surface an administrator has, so it IS recorded: one observation whose
    # *availability* status stays "ok" (the provider demonstrably answered)
    # and whose diagnostic rides in code/trigger.  That is the difference
    # from the local-programming-error case above
    # (test_ignored_programming_error_does_not_arm_or_emit_recovery), which
    # may never have reached the provider and is recorded nowhere.
    #
    # Exactly one observation: the following success emits nothing, because
    # `_needs_recovery` was never armed.  That absence is what keeps a model
    # behavior off the availability ledger.
    observations = []

    class MalformedThenSuccessfulChat(_Chat):
        def __init__(self):
            super().__init__()
            self.first = True

        def chat_json(self, messages, response_schema_hint, **kwargs):
            if self.first:
                self.first = False
                return "[]"
            return super().chat_json(messages, response_schema_hint, **kwargs)

    provider = _provider(
        chat=MalformedThenSuccessfulChat(), observation_sink=observations.append
    )
    try:
        client = provider.chat("ask_answer")
        with pytest.raises(provider_mod.ModelInvocationError):
            client.chat_json([], "{}")
        assert client.chat_json([], "{}") == '{"ok": true}'
    finally:
        provider.close()

    assert [
        (item.status, item.code, item.trigger) for item in observations
    ] == [("ok", "malformed_response", "observed_failure")]
    assert provider.scheduler_snapshot("chat").breaker_state == "closed"


def test_malformed_response_never_overwrites_a_standing_failure_row():
    # A service that is already flagged as failing keeps its "error" row: the
    # malformed observation is a diagnostic, not a recovery signal, and must
    # not clear an availability failure that no success has cleared yet.
    # Only a real success emits the ok/recovery_probe row.
    observations = []

    class FailingThenMalformedChat(_Chat):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def chat_json(self, messages, response_schema_hint, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError("provider timeout")
            return "[]"

    provider = _provider(
        chat=FailingThenMalformedChat(), observation_sink=observations.append
    )
    try:
        client = provider.chat("ask_answer")
        for _ in range(2):
            with pytest.raises(provider_mod.ModelInvocationError):
                client.chat_json([], "{}")
    finally:
        provider.close()

    assert [(item.status, item.trigger) for item in observations] == [
        ("error", "observed_failure")
    ]


def test_fatal_provider_failure_is_observed_and_opens_without_false_recovery():
    observations = []

    class FatalProviderError(RuntimeError):
        status_code = 401

    class FatalChat(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            raise FatalProviderError("provider rejected credentials")

    provider = _provider(chat=FatalChat(), observation_sink=observations.append)
    client = provider.chat("ask_answer")
    with pytest.raises(provider_mod.ModelInvocationError):
        client.chat_json([], "{}")
    provider.close()

    assert [(item.status, item.trigger) for item in observations] == [
        ("error", "observed_failure")
    ]
    assert provider.scheduler_snapshot("chat").breaker_state == "open"


def test_completion_order_not_delayed_caller_resolution_drives_recovery():
    failure_entered = threading.Event()
    failure_release = threading.Event()
    failure_finished = threading.Event()
    failure_future_done = threading.Event()
    failure_resolution_release = threading.Event()
    observed = threading.Event()
    observations = []

    class OrderedChat(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            if messages == ["fail"]:
                failure_entered.set()
                assert failure_release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
                failure_finished.set()
                raise TimeoutError("older provider failure")
            assert failure_finished.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
            return self.result

    def observer(value):
        observations.append(value)
        if len(observations) == 2:
            observed.set()

    provider = _provider(
        registry=_registry(maximum=2),
        chat=OrderedChat(),
        observation_sink=observer,
    )
    client = provider.chat("ask_answer")
    original_resolve = client._resolve

    def delayed_failure_resolve(call):
        if threading.current_thread().name.startswith("delayed-failure"):
            call.future.add_done_callback(lambda _future: failure_future_done.set())
            assert failure_future_done.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
            assert failure_resolution_release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        return original_resolve(call)

    client._resolve = delayed_failure_resolve
    failure_executor = ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="delayed-failure"
    )
    success_executor = ThreadPoolExecutor(max_workers=1)
    try:
        failed = failure_executor.submit(client.chat_json, ["fail"], "{}")
        assert failure_entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        succeeded = success_executor.submit(client.chat_json, ["success"], "{}")
        failure_release.set()
        assert failure_future_done.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        assert succeeded.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS) == '{"ok": true}'
        assert observed.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        assert [(item.status, item.trigger) for item in observations] == [
            ("error", "observed_failure"),
            ("ok", "recovery_probe"),
        ]
        assert observations[0].occurred_at <= observations[1].occurred_at
        failure_resolution_release.set()
        with pytest.raises(provider_mod.ModelInvocationError):
            failed.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS)
    finally:
        failure_release.set()
        failure_resolution_release.set()
        provider.close()
        failure_executor.shutdown()
        success_executor.shutdown()


def test_close_drains_failure_observation_even_when_caller_resolves_late():
    transport_entered = threading.Event()
    transport_release = threading.Event()
    future_done = threading.Event()
    resolution_release = threading.Event()
    observer_entered = threading.Event()
    observer_release = threading.Event()
    observations = []

    class BlockingFailureChat(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            transport_entered.set()
            assert transport_release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
            raise TimeoutError("provider failed during close")

    def observer(value):
        observations.append(value)
        observer_entered.set()
        assert observer_release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)

    provider = _provider(
        registry=_registry(maximum=1),
        chat=BlockingFailureChat(),
        observation_sink=observer,
    )
    client = provider.chat("ask_answer")
    original_resolve = client._resolve

    def delayed_resolve(call):
        call.future.add_done_callback(lambda _future: future_done.set())
        assert future_done.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        assert resolution_release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        return original_resolve(call)

    client._resolve = delayed_resolve
    caller = ThreadPoolExecutor(max_workers=1)
    closer = ThreadPoolExecutor(max_workers=1)
    try:
        result = caller.submit(client.chat_json, [], "{}")
        assert transport_entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        closing = closer.submit(provider.close)
        transport_release.set()
        assert future_done.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        assert observer_entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        time.sleep(0.03)
        assert not closing.done()
        observer_release.set()
        closing.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS)
        assert [(item.status, item.trigger) for item in observations] == [
            ("error", "observed_failure")
        ]
        resolution_release.set()
        with pytest.raises(provider_mod.ModelInvocationError):
            result.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS)
    finally:
        transport_release.set()
        observer_release.set()
        resolution_release.set()
        provider.close()
        caller.shutdown()
        closer.shutdown()


def test_close_cancels_queued_rerank_call_without_deadlock():
    entered = threading.Event()
    release = threading.Event()

    class BlockingReranker(_Reranker):
        def _rerank_batch(self, query, documents):
            entered.set()
            assert release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
            return [{"index": 0, "relevance_score": 1.0}]

    provider = _provider(
        registry=_registry(maximum=1), reranker=BlockingReranker()
    )
    client = provider.rerank("retrieval_rerank")
    executor = ThreadPoolExecutor(max_workers=3)
    try:
        active = executor.submit(client.rerank, "q", ["a"])
        assert entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        queued = executor.submit(client.rerank, "q", ["b"])
        deadline = time.monotonic() + _RENDEZVOUS_TIMEOUT_SECONDS
        while provider.scheduler_snapshot("rerank").queued != 1:
            assert time.monotonic() < deadline
            time.sleep(0.005)
        closing = executor.submit(provider.close)
        release.set()
        assert active.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS) == [0]
        assert queued.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS) == [0]
        closing.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS)
    finally:
        release.set()
        provider.close()
        executor.shutdown()


def test_close_prevents_unmaterialized_construction_and_closes_raw_once():
    constructed = []
    provider = RuntimeModelProvider(
        Settings(_env_file=None, event_log_enabled=False, llm_log_enabled=False),
        _EventLog(),
        registry=_registry(),
        chat_factory=lambda service: constructed.append(service.id) or _Chat(),
    )
    provider.close()
    provider.close()

    with pytest.raises(Exception) as caught:
        provider.chat("ask_answer")
    assert getattr(caught.value, "code", "") == "model_service_unavailable"
    assert constructed == []


def test_close_stops_all_service_admission_before_waiting_for_active_work():
    services = {
        "first": _service("first", "chat", 1),
        "second": _service("second", "chat", 1),
    }
    registry = SystemModelServiceRegistry(
        services,
        {"ask_answer": "first", "query_rewrite": "second"},
    )
    entered = threading.Event()
    release = threading.Event()

    class ClosableChat(_Chat):
        def __init__(self, *, block=False) -> None:
            super().__init__()
            self.block = block
            self.close_calls = 0
            self.transport_calls = 0

        def chat_json(self, messages, response_schema_hint, **kwargs):
            self.transport_calls += 1
            if self.block:
                entered.set()
                assert release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
            return self.result

        def close(self):
            self.close_calls += 1

    raws = {"first": ClosableChat(block=True), "second": ClosableChat()}
    provider = RuntimeModelProvider(
        Settings(_env_file=None, event_log_enabled=False, llm_log_enabled=False),
        _EventLog(),
        registry=registry,
        chat_factory=lambda service: raws[service.id],
    )
    first = provider.chat("ask_answer")
    second = provider.chat("query_rewrite")
    executor = ThreadPoolExecutor(max_workers=2)
    try:
        active = executor.submit(first.chat_json, [], "{}")
        assert entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        closing = executor.submit(provider.close)
        deadline = time.monotonic() + _RENDEZVOUS_TIMEOUT_SECONDS
        while not provider._closing:
            assert time.monotonic() < deadline
            time.sleep(0.005)
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            second.chat_json([], "{}")
        assert caught.value.code == "model_service_unavailable"
        assert raws["second"].transport_calls == 0
        release.set()
        assert active.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS) == '{"ok": true}'
        closing.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS)
        provider.close()
        assert [raw.close_calls for raw in raws.values()] == [1, 1]
    finally:
        release.set()
        executor.shutdown()


def test_close_and_submit_share_one_atomic_provider_admission_boundary():
    services = {
        "first": _service("first", "chat", 1),
        "second": _service("second", "chat", 1),
    }
    registry = SystemModelServiceRegistry(
        services,
        {"ask_answer": "first", "query_rewrite": "second"},
    )

    class ClosableChat(_Chat):
        def __init__(self) -> None:
            super().__init__()
            self.close_calls = 0
            self.transport_calls = 0

        def chat_json(self, messages, response_schema_hint, **kwargs):
            self.transport_calls += 1
            return self.result

        def close(self):
            self.close_calls += 1

    raws = {"first": ClosableChat(), "second": ClosableChat()}
    provider = RuntimeModelProvider(
        Settings(_env_file=None, event_log_enabled=False, llm_log_enabled=False),
        _EventLog(),
        registry=registry,
        chat_factory=lambda service: raws[service.id],
    )
    first = provider.chat("ask_answer")
    second = provider.chat("query_rewrite")
    stop_entered = threading.Event()
    allow_stop = threading.Event()
    submit_entered = threading.Event()
    original_stop_admission = first._runtime.scheduler.stop_admission

    def blocked_stop_admission():
        stop_entered.set()
        assert allow_stop.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        original_stop_admission()

    first._runtime.scheduler.stop_admission = blocked_stop_admission
    executor = ThreadPoolExecutor(max_workers=3)
    try:
        closing = executor.submit(provider.close)
        assert stop_entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        assert provider._closing is True
        assert provider._closed is False

        def submit_after_close_started():
            submit_entered.set()
            return second.chat_json([], "{}")

        late_call = executor.submit(submit_after_close_started)
        assert submit_entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            late_call.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS)
        assert caught.value.code == "model_service_unavailable"
        assert raws["second"].transport_calls == 0

        concurrent_close = executor.submit(provider.close)
        allow_stop.set()
        closing.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS)
        concurrent_close.result(timeout=_RENDEZVOUS_TIMEOUT_SECONDS)
        assert raws["second"].transport_calls == 0
        assert [raw.close_calls for raw in raws.values()] == [1, 1]
    finally:
        allow_stop.set()
        executor.shutdown()


# ── Failure phenomenon in the Ask payload ─────────────────────────────────
# ``note_model_error`` used to flatten every rejected reply to the bare
# ``malformed_response`` code and every consumer-side verdict to
# ``upstream_error`` with no service identity, so the banner could only say
# "model X call failed". These pin the three facts the banner now renders:
# WHICH physical service, WHAT the reply did (closed-set ``detail``), and the
# provider's ``finish_reason`` when the transport reported one.


def _noted_rows(provider, stage, error, workload_id):
    from app.core.ask_context import _ASK_MODEL_ERRORS

    sink: list = []
    token = _ASK_MODEL_ERRORS.set(sink)
    try:
        provider.note_model_error(stage, error, workload_id=workload_id)
    finally:
        _ASK_MODEL_ERRORS.reset(token)
    return sink


@pytest.mark.parametrize("finish_reason", ["stop", "length"])
def test_finish_reason_controls_missing_brace_recovery_and_event(finish_reason):
    class StatsChat(_Chat):
        supports_call_stats = True

        def chat_json(self, messages, response_schema_hint, **kwargs):
            kwargs[provider_mod.CALL_STATS_KWARG]["finish_reason"] = finish_reason
            return '{"reason":"核实"'

    events = _EventLog()
    provider = _provider(
        chat=StatsChat(), events=events, registry=_registry(bind_reasoning=True),
    )
    try:
        client = provider.chat("reasoning_agent")
        if finish_reason == "stop":
            assert json.loads(client.chat_json([], '{"reason":""}')) == {"reason": "核实"}
        else:
            with pytest.raises(provider_mod.ModelInvocationError) as caught:
                client.chat_json([], '{"reason":""}')
            assert caught.value.finish_reason == "length"
        closed = [
            (event["status"], event["reason"]) for event in events.events
            if event.get("kind") == "model_json_repair" and event["status"] == "closed"
        ]
        assert closed == ([("closed", "missing_close_brace")] if finish_reason == "stop" else [])
    finally:
        provider.close()


def test_rejected_reply_reason_reaches_the_ask_payload_as_detail():
    class LengthStats(_Chat):
        supports_call_stats = True

        def chat_json(self, messages, response_schema_hint, **kwargs):
            sink = kwargs.get(provider_mod.CALL_STATS_KWARG)
            if isinstance(sink, dict):
                sink["finish_reason"] = "length"
            return ""

    provider = _provider(chat=LengthStats())
    try:
        stats: dict = {}
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            provider.chat("ask_answer").chat_json(
                [], '{"answer":"","grounded":true}', call_stats=stats,
            )
        [row] = _noted_rows(provider, "answer", caught.value, "ask_answer")
    finally:
        provider.close()

    assert caught.value.detail == "empty"
    assert caught.value.finish_reason == "length"
    assert row["service_id"] == "chat"
    assert row["service_name"] == "安全服务-chat"
    assert row["model"] == "safe-chat"
    assert row["message"] == "malformed_response"
    assert row["detail"] == "empty"
    assert row["finish_reason"] == "length"


def test_consumer_side_malformed_verdict_names_the_bound_service():
    from app.services.model_work import MalformedModelResponse

    provider = _provider(registry=_registry(chat_model="gateway-alias"))
    try:
        [row] = _noted_rows(
            provider, "answer",
            MalformedModelResponse("empty after retry", reason="empty_answer"),
            "ask_answer",
        )
        # A workload nothing is bound to keeps a blank identity — never
        # invented from a caller hint.
        [unbound] = _noted_rows(
            provider, "answer",
            MalformedModelResponse("empty after retry", reason="empty_answer"),
            "reasoning_agent",
        )
    finally:
        provider.close()

    assert (row["service_id"], row["service_name"], row["model"]) == (
        "chat", "安全服务-chat", "gateway-alias"
    )
    assert (row["message"], row["detail"]) == ("malformed_response", "empty_answer")
    assert (unbound["service_id"], unbound["service_name"], unbound["model"]) == (
        "", "", ""
    )
    assert (unbound["message"], unbound["detail"]) == (
        "malformed_response", "empty_answer"
    )


def test_untyped_failures_carry_no_detail_and_deployment_codes_survive():
    class Rejecting(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            error = RuntimeError("model 'x' does not exist")
            error.code = "model_not_found"
            raise error

    provider = _provider(chat=Rejecting())
    try:
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            provider.chat("ask_answer").chat_json([], "{}")
        [typed_row] = _noted_rows(provider, "answer", caught.value, "ask_answer")
        [raw_row] = _noted_rows(
            provider, "answer", RuntimeError("upstream 503"), "ask_answer"
        )
    finally:
        provider.close()

    assert typed_row["message"] == "model_not_found"
    assert (typed_row["detail"], typed_row["finish_reason"]) == ("", "")
    assert raw_row["message"] == "upstream_error"
    assert (raw_row["detail"], raw_row["finish_reason"]) == ("", "")
    assert raw_row["service_id"] == "chat"


def test_finish_reason_is_collected_without_a_caller_supplied_sink():
    """Ordinary Ask synthesis passes no ``call_stats``; the adapter must still
    read the transport's finish_reason back so the banner can say "truncated"
    (codex #717 R1 P2)."""
    class LengthStats(_Chat):
        supports_call_stats = True

        def chat_json(self, messages, response_schema_hint, **kwargs):
            self.calls.append({"messages": messages, "kwargs": kwargs})
            sink = kwargs.get(provider_mod.CALL_STATS_KWARG)
            if isinstance(sink, dict):
                sink["finish_reason"] = "length"
            return ""

    raw = LengthStats()
    provider = _provider(chat=raw)
    try:
        with pytest.raises(provider_mod.ModelInvocationError) as caught:
            provider.chat("ask_answer").chat_json([], '{"answer":"","grounded":true}')
        [row] = _noted_rows(provider, "answer", caught.value, "ask_answer")
    finally:
        provider.close()

    assert provider_mod.CALL_STATS_KWARG in raw.calls[0]["kwargs"]
    assert caught.value.finish_reason == "length"
    assert (row["detail"], row["finish_reason"]) == ("empty", "length")


def test_no_stats_kwarg_is_forwarded_to_a_client_that_does_not_declare_it():
    class Strict(_Chat):
        def chat_json(self, messages, response_schema_hint, **kwargs):
            assert provider_mod.CALL_STATS_KWARG not in kwargs
            return self.result

    provider = _provider(chat=Strict())
    try:
        assert provider.chat("ask_answer").chat_json([], "{}") == '{"ok": true}'
    finally:
        provider.close()


# ── Rerank: optional caller cancel signal and time budget ─────────────────
# Reasoning's passage-selection rerank passes both; chunk mode's mix branch
# passes neither and keeps the historical blocking wait.  The budget bounds
# only the queue deadline and the caller's wait -- it never reaches the raw
# client as an HTTP timeout (a caller's private budget must not mark the
# shared service unhealthy and open its breaker).


class _BlockingReranker(_Reranker):
    max_docs = 10

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.batch_kwargs: list = []

    def _rerank_batch(self, query, documents, **kwargs):
        self.batch_kwargs.append(dict(kwargs))
        self.entered.set()
        self.release.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        return [{"index": i, "relevance_score": 1.0 - i / 10}
                for i in range(len(documents))]


def _spy_submissions(client):
    seen: list = []
    real_submit = client._submit

    def _spy(runtime, invoke, **kwargs):
        call = real_submit(runtime, invoke, **kwargs)
        seen.append((kwargs, call.context))
        return call

    client._submit = _spy
    return seen


def test_rerank_forwards_cancel_event_and_deadline_but_no_http_timeout():
    raw = _BlockingReranker()
    raw.release.set()
    provider = _provider(registry=_registry(maximum=1), reranker=raw)
    try:
        client = provider.rerank("retrieval_rerank")
        seen = _spy_submissions(client)
        cancel = threading.Event()
        before = time.monotonic()
        assert client.rerank(
            "q", ["a", "b"], cancel_event=cancel, timeout=5.0) == [0, 1]
        kwargs, context = seen[0]
        assert kwargs["cancel_event"] is cancel
        assert before + 5.0 <= context.deadline_at <= time.monotonic() + 5.0
        # The budget never becomes the physical client's HTTP timeout.
        assert raw.batch_kwargs == [{}]
        # Default path: no caller deadline at all.
        seen.clear()
        assert client.rerank("q", ["a", "b"]) == [0, 1]
        assert seen[0][0]["cancel_event"] is None
        assert seen[0][0]["deadline_at"] is None
        assert raw.batch_kwargs == [{}, {}]
    finally:
        provider.close()


def test_rerank_budget_only_tightens_the_default_queue_deadline():
    raw = _BlockingReranker()
    raw.release.set()
    provider = _provider(registry=_registry(maximum=1), reranker=raw)
    try:
        client = provider.rerank("retrieval_rerank")
        seen = _spy_submissions(client)
        client.rerank("q", ["a"], timeout=60.0)
        # Interactive default is 30 s: a 60 s budget may not extend it.
        assert seen[0][1].deadline_at <= time.monotonic() + 30.0
    finally:
        provider.close()


def test_rerank_cancel_signal_raises_and_emits_a_cancelled_scheduler_event():
    raw = _BlockingReranker()
    events = _EventLog()
    provider = _provider(
        registry=_registry(maximum=1), reranker=raw, events=events)
    errors: list = []
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        client = provider.rerank("retrieval_rerank")
        seen = _spy_submissions(client)
        cancel = threading.Event()
        pending = executor.submit(
            client.rerank, "q", ["a", "b"], errors.append, cancel_event=cancel)
        assert raw.entered.wait(_RENDEZVOUS_TIMEOUT_SECONDS)
        cancel.set()
        with pytest.raises(AskCancelled):
            pending.result(_RENDEZVOUS_TIMEOUT_SECONDS)
        assert errors == []
        support_id = seen[0][1].support_id
        assert any(
            event.get("kind") == "model_scheduler"
            and event.get("status") == "cancelled"
            and event.get("support_id") == support_id
            for event in events.events
        )
    finally:
        raw.release.set()
        executor.shutdown()
        provider.close()


def test_rerank_timeout_emits_an_error_event_and_spares_the_breaker():
    raw = _BlockingReranker()
    events = _EventLog()
    provider = _provider(
        registry=_registry(maximum=1), reranker=raw, events=events)
    errors: list = []
    try:
        client = provider.rerank("retrieval_rerank")
        # Three budget overruns in a row: the breaker's transient threshold.
        for _ in range(3):
            assert client.rerank(
                "q", ["a", "b", "c"], errors.append, timeout=0.1) == [0, 1, 2]
        assert len(errors) == 3
        assert {error.code for error in errors} == {"model_queue_timeout"}
        assert all(error.support_id for error in errors)
        scheduler_errors = {
            event["support_id"] for event in events.events
            if event.get("kind") == "model_scheduler"
            and event.get("status") == "error"
        }
        assert {error.support_id for error in errors} <= scheduler_errors
        # No HTTP timeout was forced on the slow-but-working service, so the
        # abandoned calls were never counted as provider failures.
        assert all(kwargs == {} for kwargs in raw.batch_kwargs)
        assert provider.scheduler_snapshot("rerank").breaker_state == "closed"
    finally:
        raw.release.set()
        provider.close()

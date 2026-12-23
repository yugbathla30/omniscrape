"""Every provider's request format, error paths, retries and the repair step, against the local fake servers."""

from __future__ import annotations

import json
import socket
import time

import pytest
from test_llm_fakes import SECRET, FakeModel, Reply, running_model

from omniscrape.errors import LLMError
from omniscrape.llm import LLMProvider, get_provider, register_provider
from omniscrape.llm.base import Completion, HTTPProvider, LLMConfigError, provider_names

SCHEMA = {
    "type": "object",
    "properties": {"city": {"type": "string"}},
    "required": ["city"],
    "additionalProperties": False,
}
PROVIDERS = ["openai_compatible", "ollama", "gemini"]


@pytest.fixture
def fake():
    with running_model() as model:
        yield model


def provider_for(fake: FakeModel, name: str, **settings) -> HTTPProvider:
    provider = get_provider(fake.settings(name, **settings))
    assert isinstance(provider, HTTPProvider)
    provider.backoff_seconds = 0.01
    return provider


async def ask(provider: LLMProvider) -> dict:
    try:
        return await provider.complete_json(
            system="You name cities.", prompt="Capital of France?", schema=SCHEMA
        )
    finally:
        await provider.aclose()


# ------------------------------------------------------------------ registry


def test_no_provider_when_disabled(fake: FakeModel):
    assert get_provider(fake.settings("none")) is None
    assert get_provider(fake.settings("ollama", llm_model="")) is None


def test_builtin_providers_are_registered():
    assert set(provider_names()) >= set(PROVIDERS)


async def test_an_unknown_provider_is_reported_on_first_use(fake: FakeModel):
    provider = get_provider(fake.settings("opnai"))
    with pytest.raises(
        LLMConfigError, match=r'Unknown model provider "opnai".*gemini, ollama, openai_compatible'
    ):
        await ask(provider)


async def test_adding_a_provider_takes_one_class(fake: FakeModel):
    @register_provider("echo_test")
    class EchoProvider(HTTPProvider):
        title = "Echo"
        modes = ("plain",)

        def build(self, system, messages, schema, mode):
            return "/api/chat", {}, {"model": self.model, "stream": False, "messages": messages}

        def read(self, data):
            return Completion(data["message"]["content"])

    fake.answers = [{"city": "Paris"}]
    provider = provider_for(fake, "echo-test")
    assert await ask(provider) == {"city": "Paris"}
    assert provider.label == "echo_test:test-model"


# ------------------------------------------------------------------ request formats


@pytest.mark.parametrize("name", PROVIDERS)
async def test_answer_and_usage(fake: FakeModel, name: str):
    fake.answers = [{"city": "Paris"}]
    provider = provider_for(fake, name)
    assert await ask(provider) == {"city": "Paris"}
    assert (provider.usage.requests, provider.usage.input_tokens, provider.usage.output_tokens) == (1, 11, 7)
    assert "Capital of France?" in fake.calls[0].text


async def test_openai_request(fake: FakeModel):
    fake.answers = [{"city": "Paris"}]
    await ask(provider_for(fake, "openai_compatible"))
    call = fake.calls[0]
    assert call.path == "/v1/chat/completions"
    assert call.headers["authorization"] == f"Bearer {SECRET}"
    assert [m["role"] for m in call.body["messages"]] == ["system", "user"]
    assert call.body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "answer", "strict": True, "schema": SCHEMA},
    }
    assert not {"temperature", "max_tokens"} & call.body.keys()


@pytest.mark.parametrize("suffix", ["", "/", "/v1", "/v1/", "/v1/chat/completions"])
async def test_openai_address_variations(fake: FakeModel, suffix: str):
    fake.answers = [{"city": "Paris"}]
    await ask(provider_for(fake, "openai", llm_base_url=fake.url + suffix, llm_api_key=""))
    assert fake.calls[0].path == "/v1/chat/completions"
    assert "authorization" not in fake.calls[0].headers


@pytest.mark.parametrize(
    ("refused", "used"),
    [(set(), "json_schema"), ({"json_schema"}, "json_object"), ({"json_schema", "json_object"}, None)],
)
async def test_openai_falls_back_to_simpler_formats_and_remembers(
    fake: FakeModel, refused: set[str], used: str | None
):
    fake.answers, fake.refused_formats = [{"city": "Paris"}], refused
    provider = provider_for(fake, "openai_compatible")
    assert await provider.complete_json(system="s", prompt="p", schema=SCHEMA) == {"city": "Paris"}
    assert len(fake.calls) == len(refused) + 1
    last = fake.calls[-1].body
    assert (last.get("response_format") or {}).get("type") == used
    if refused:  # without enforcement the model has to be told the schema
        assert json.dumps(SCHEMA, separators=(",", ":")) in last["messages"][0]["content"]
    await ask(provider)
    assert len(fake.calls) == len(refused) + 2


async def test_openai_content_parts_and_errors_inside_a_200(fake: FakeModel):
    fake.answers = [Reply(200, {"error": {"code": 502, "message": "Upstream failed"}}), Reply(200, {"choices": [{"message": {"content": [{"type": "text", "text": '{"city": "Paris"}'}]}, "finish_reason": "stop"}]})]  # fmt: skip
    provider = provider_for(fake, "openai_compatible")
    assert await ask(provider) == {"city": "Paris"}
    assert provider.usage.retries == 1


async def test_ollama_request(fake: FakeModel):
    fake.answers = [{"city": "Paris"}]
    await ask(provider_for(fake, "ollama", llm_base_url=f"{fake.url}/api", llm_api_key=""))
    call = fake.calls[0]
    assert call.path == "/api/chat"
    assert call.body["format"] == SCHEMA
    assert call.body["stream"] is False
    assert call.body["options"] == {"temperature": 0, "num_ctx": 4096}
    assert '"city"' in call.body["messages"][0]["content"]


async def test_ollama_window_grows_with_the_prompt_and_old_servers_get_plain_json_mode(fake: FakeModel):
    fake.answers, fake.refused_formats = [{"city": "Paris"}], {"schema"}
    provider = provider_for(fake, "ollama")
    await provider.complete_json(system="s", prompt="x" * 30_000, schema=SCHEMA)
    assert fake.calls[-1].body["options"]["num_ctx"] == 16_384
    assert fake.calls[-1].body["format"] == "json"
    await provider.aclose()


async def test_gemini_request(fake: FakeModel):
    fake.answers, fake.refused_formats = [{"city": "Paris"}], {"json_schema"}
    await ask(provider_for(fake, "gemini", llm_model="models/gemini-pro"))
    first, second = fake.calls
    assert first.path == "/v1beta/models/gemini-pro:generateContent"
    assert SECRET not in first.path
    assert first.body["generationConfig"] == {
        "responseMimeType": "application/json",
        "responseJsonSchema": SCHEMA,
    }
    assert second.body["generationConfig"] == {"responseMimeType": "application/json"}
    assert first.body["systemInstruction"]["parts"][0]["text"].startswith("You name cities.")


# ------------------------------------------------------------------ repair


@pytest.mark.parametrize("name", PROVIDERS)
async def test_one_repair_with_the_reason(fake: FakeModel, name: str):
    fake.answers = ['{"town": "Paris"}', {"city": "Paris"}]
    provider = provider_for(fake, name)
    assert await ask(provider) == {"city": "Paris"}
    assert provider.usage.repairs == 1
    assert "answer.city is missing" in fake.calls[1].text
    turns = fake.calls[1].body.get("messages") or fake.calls[1].body["contents"]
    assert [t["role"] for t in turns if t["role"] != "system"] == [
        "user",
        "model" if name == "gemini" else "assistant",
        "user",
    ]


async def test_gives_up_after_the_second_bad_answer(fake: FakeModel):
    fake.answers = ["no idea"]
    provider = provider_for(fake, "ollama")
    with pytest.raises(LLMError, match="did not send usable JSON after two tries"):
        await ask(provider)
    assert len(fake.calls) == 2


async def test_repair_asks_the_budget_first(fake: FakeModel):
    async def closed() -> bool:
        return False

    fake.answers = ["no idea"]
    provider = provider_for(fake, "ollama")
    provider.repair_gate = closed
    with pytest.raises(LLMError, match="no model calls are left"):
        await ask(provider)
    assert len(fake.calls) == 1


# ------------------------------------------------------------------ failures


@pytest.mark.parametrize("status", [429, 500, 503, 529])
async def test_transient_errors_are_retried(fake: FakeModel, status: int):
    fake.answers = [Reply(status), Reply(status), {"city": "Paris"}]
    provider = provider_for(fake, "gemini")
    assert await ask(provider) == {"city": "Paris"}
    assert provider.usage.retries == 2


async def test_retries_end(fake: FakeModel):
    fake.answers = [Reply(503, {"error": {"message": "Overloaded"}})]
    provider = provider_for(fake, "openai_compatible")
    with pytest.raises(LLMError, match=r"had a server error \(HTTP 503\)\. It said: Overloaded\.") as error:
        await ask(provider)
    assert len(fake.calls) == 3
    assert error.value.status_code == 503
    assert provider.usage.errors == 1


async def test_retry_after_is_honored(fake: FakeModel):
    fake.answers = [Reply(429, headers={"retry-after": "0.3"}), {"city": "Paris"}]
    started = time.monotonic()
    assert await ask(provider_for(fake, "ollama")) == {"city": "Paris"}
    assert time.monotonic() - started >= 0.3


@pytest.mark.parametrize("headers", [{"retry-after": "3600"}, {"x-should-retry": "false"}])
async def test_no_retry_when_it_is_pointless(fake: FakeModel, headers: dict[str, str]):
    fake.answers = [Reply(429, {"error": {"message": "Monthly limit reached"}}, headers)]
    with pytest.raises(LLMError, match="limiting requests.*Monthly limit reached"):
        await ask(provider_for(fake, "gemini"))
    assert len(fake.calls) == 1


async def test_timeout(fake: FakeModel):
    fake.answers = [Reply(200, delay=0.6)]
    with pytest.raises(
        LLMError, match=r"Ollama did not answer within 0\.1 seconds\. Raise OMNI_LLM_TIMEOUT_SECONDS"
    ):
        await ask(provider_for(fake, "ollama", llm_timeout_seconds=0.1))
    assert len(fake.calls) == 2  # slow servers get one more try, not two


async def test_unreachable_server(fake: FakeModel):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with pytest.raises(
        LLMError, match=rf"Could not reach Ollama at http://127\.0\.0\.1:{port} .*OMNI_LLM_BASE_URL"
    ):
        await ask(provider_for(fake, "ollama", llm_base_url=f"http://user:{SECRET}@127.0.0.1:{port}"))


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (
            Reply(401, {"error": {"message": f"Incorrect API key provided: {SECRET}."}}),
            r"rejected the API key \(HTTP 401\)\. Check OMNI_LLM_API_KEY",
        ),
        (Reply(402, {"error": {"message": "No credit"}}), "billing problem"),
        (
            Reply(404, {"error": "model 'test-model' not found"}),
            'has no model "test-model".*Check OMNI_LLM_MODEL',
        ),
        (Reply(307, headers={"location": "https://elsewhere.example/"}), "redirects elsewhere"),
        (Reply(200, b"<html>Welcome</html>", {"content-type": "text/html"}), "did not answer with JSON"),
    ],
)
async def test_configuration_problems_are_clear_and_final(fake: FakeModel, reply: Reply, message: str):
    fake.answers = [reply]
    with pytest.raises(LLMConfigError, match=message) as error:
        await ask(provider_for(fake, "openai_compatible"))
    assert len(fake.calls) == 1
    assert SECRET not in str(error.value)


async def test_unknown_response_shape(fake: FakeModel):
    fake.answers = [Reply(200, {"hello": "world"})]
    with pytest.raises(LLMError, match="unknown format"):
        await ask(provider_for(fake, "openai_compatible"))


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("openai_compatible", "length"),
        ("ollama", "length"),
        ("gemini", "MAX_TOKENS"),
    ],
)
async def test_cut_off_answers_are_not_repaired(fake: FakeModel, name: str, reason: str):
    fake.answers, fake.finish = ['{"city": "Par'], reason
    with pytest.raises(LLMError, match="stopped before its answer was complete"):
        await ask(provider_for(fake, name))
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    ("name", "reason"),
    [("openai_compatible", "content_filter"), ("gemini", "SAFETY")],
)
async def test_refusals(fake: FakeModel, name: str, reason: str):
    fake.answers, fake.finish = ["I can't do that."], reason
    with pytest.raises(LLMError, match="declined this request"):
        await ask(provider_for(fake, name))


@pytest.mark.parametrize("name", ["openai_compatible", "gemini"])
async def test_missing_key_is_noticed_before_any_request(fake: FakeModel, name: str):
    provider = get_provider(fake.settings(name, llm_base_url=None, llm_api_key=""))
    with pytest.raises(LLMConfigError, match="needs an API key. Set OMNI_LLM_API_KEY"):
        await ask(provider)


async def test_bad_address(fake: FakeModel):
    with pytest.raises(LLMConfigError, match="OMNI_LLM_BASE_URL is not a web address"):
        await ask(get_provider(fake.settings("ollama", llm_base_url="localhost:11434")))


@pytest.mark.parametrize("name", PROVIDERS)
async def test_secrets_stay_out_of_logs_and_reprs(fake: FakeModel, name: str, capfd, caplog):
    fake.answers = [Reply(500, {"error": {"message": f"key {SECRET} caused trouble"}})]
    provider = provider_for(fake, name)
    with pytest.raises(LLMError) as error:
        await ask(provider)
    output = capfd.readouterr()
    assert SECRET not in f"{output.out}{output.err}{caplog.text}{error.value}{provider!r}"

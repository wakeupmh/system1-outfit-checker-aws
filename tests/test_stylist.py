import asyncio

import pytest
from fastapi.testclient import TestClient

from strands.types.exceptions import ModelThrottledException

import stylist.app as stylist_app
from stylist.app import CANNED_ADVICE, CANNED_CHOICE_ADVICE, CannedLlm, Stylist, build_app, stylist_from_env

VERDICT = {"score": 72, "level": 2.44, "probs": [0.01, 0.08, 0.4, 0.38, 0.13],
           "facts": {"person": 0.97, "formality": "smart_casual", "palette": "neutral", "shoes": 0.91},
           "ms": 143.2, "model": "m"}
ORIGIN = "http://localhost:9000"


def client(model=None):
    return TestClient(build_app(Stylist(model or CannedLlm()), [ORIGIN]))


# The path the page and make warm call.
def test_health():
    assert client().get("/health").status_code == 200


def test_style_returns_the_agents_advice_with_cors_for_allowed_origins():
    r = client().post("/style", json={"verdict": VERDICT}, headers={"origin": ORIGIN})
    assert r.status_code == 200
    assert r.json() == {"advice": CANNED_ADVICE}
    assert r.headers["access-control-allow-origin"] == ORIGIN


def test_other_origins_get_no_cors_header():
    r = client().post("/style", json={"verdict": VERDICT}, headers={"origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def test_without_origins_the_app_sends_no_cors_headers_and_leaves_them_to_the_function_url():
    # Two access-control-allow-origin headers on one reply and the browser refuses it.
    c = TestClient(build_app(Stylist(CannedLlm()), []))
    r = c.post("/style", json={"verdict": VERDICT}, headers={"origin": ORIGIN})
    assert r.status_code == 200 and "access-control-allow-origin" not in r.headers


def test_style_rejects_a_missing_verdict():
    assert client().post("/style", json={}).status_code == 422


class RecordingLlm(CannedLlm):
    def __init__(self):
        super().__init__("rec", "ok")
        self.calls, self.systems = [], []

    @property
    def parts(self):
        return [p for messages in self.calls for m in messages for p in m["content"]]

    @property
    def prompt(self):
        return " ".join(p["text"] for p in self.parts)

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        self.calls.append([dict(m) for m in messages])
        self.systems.append(system_prompt)
        async for event in super().stream(messages, tool_specs, system_prompt, **kwargs):
            yield event


def test_the_agent_sees_only_the_verdict_facts_as_text():
    llm = RecordingLlm()
    verdict = {**VERDICT, "image": "data:image/jpeg;base64,AAAA"}
    assert client(llm).post("/style", json={"verdict": verdict}).json() == {"advice": "ok"}
    assert llm.parts and all(set(p) == {"text"} for p in llm.parts)
    text = llm.prompt
    for fact in ("72/100", "2.44", "97%", "esporte fino", "neutra", "91%"):
        assert fact in text
    assert "smart_casual" not in text and "base64" not in text and "143.2" not in text


# What /choose returns: fits only. The page adds each look's facts from /facts before it asks for advice.
CHOICE = {"occasion": "jantar romântico", "pick": 1, "confident": True, "margin": 0.88,
          "looks": [{"fit": 18, "level": 1.09, "probs": [0.3, 0.4, 0.2, 0.08, 0.02]},
                    {"fit": 73, "level": 1.97, "probs": [0.05, 0.2, 0.4, 0.3, 0.05]}],
          "ms": 2512.4, "model": "m"}
FACTS = [{"person": 0.95, "formality": "athleisure", "palette": "neutral", "shoes": 0.13},
         {"person": 0.79, "formality": "casual", "palette": "pastel", "shoes": 0.12}]


def with_facts(choice=CHOICE):
    return {**choice, "looks": [dict(look, facts=facts) for look, facts in zip(choice["looks"], FACTS)]}


def test_mock_mode_answers_a_choice_in_portuguese_and_a_verdict_as_before(monkeypatch):
    monkeypatch.setenv("STYLIST_MOCK", "1")
    mock = TestClient(build_app(stylist_from_env(), [ORIGIN]))
    choice = mock.post("/style", json={"choice": CHOICE})
    verdict = mock.post("/style", json={"verdict": VERDICT})
    assert choice.status_code == verdict.status_code == 200
    advice = choice.json()["advice"]
    assert advice == CANNED_CHOICE_ADVICE
    assert 2 <= advice.count(".") <= 4 and "look" in advice and " é " in advice
    assert verdict.json() == {"advice": CANNED_ADVICE}


def test_the_agent_sees_only_the_choice_facts_as_text():
    llm = RecordingLlm()
    choice = {**with_facts(), "images": ["data:image/jpeg;base64,AAAA"]}
    assert client(llm).post("/style", json={"choice": choice}).json() == {"advice": "ok"}
    assert llm.parts and all(set(p) == {"text"} for p in llm.parts)
    text = llm.prompt
    for fact in ("jantar romântico", "look B entre 2 looks", "Look A:", "Look B:", "0.88", "18/100", "73/100", "95%", "12%"):
        assert fact in text
    # The labels go in in Portuguese: given "smart_casual", the model quoted it back on screen.
    assert "Traje: esportivo. Paleta: neutra." in text and "Traje: casual. Paleta: pastel." in text
    assert "athleisure" not in text and "smart_casual" not in text
    assert "look 2" not in text and "Look 2" not in text
    assert "base64" not in text and "2512" not in text


def test_a_choice_without_facts_is_explained_from_the_fits_and_the_margin_alone():
    # /facts can fail on stage; the pick is already on screen and still deserves an explanation.
    llm = RecordingLlm()
    assert client(llm).post("/style", json={"choice": CHOICE}).json() == {"advice": "ok"}
    text = llm.prompt
    for fact in ("jantar romântico", "look B entre 2 looks", "Look A:", "Look B:", "0.88", "18/100", "73/100"):
        assert fact in text
    assert "Traje" not in text and "Paleta" not in text and "Pessoa visível" not in text


@pytest.mark.parametrize(
    "body",
    [
        {"verdict": VERDICT, "choice": CHOICE},
        {"choice": {**CHOICE, "pick": 2}},
        {"choice": {**CHOICE, "pick": -1}},
        {"choice": {**CHOICE, "looks": CHOICE["looks"][:1], "pick": 0}},
        {"choice": {**CHOICE, "occasion": ""}},
    ],
)
def test_style_rejects_malformed_choices(body):
    assert client().post("/style", json=body).status_code == 422


# When Bedrock is late, refuses or says nothing, the show goes on with a plain reading of the numbers.
FALLBACK = "O estilista não respondeu a tempo, então vai a leitura dos números:"


class SlowLlm(CannedLlm):
    async def stream(self, *args, **kwargs):
        await asyncio.sleep(30)
        yield {}  # pragma: no cover


class RefusingLlm(CannedLlm):
    async def stream(self, *args, **kwargs):
        raise ModelThrottledException("ThrottlingException: Too many requests")
        yield  # pragma: no cover


class SilentLlm(CannedLlm):
    def __init__(self):
        super().__init__("silent", "   ")


def quick(model):
    """A stylist that gives up on Bedrock after 50 ms."""
    return TestClient(build_app(Stylist(model, timeout_s=0.05), [ORIGIN]))


def env_stylist(monkeypatch, fallback_models=None):
    """The model ids and time limit stylist_from_env() builds. Making a Bedrock client needs a region, not an account."""
    for name in ("STYLIST_MOCK", "STYLIST_MODEL", "STYLIST_FALLBACK_MODELS", "STYLIST_TIMEOUT_S"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    if fallback_models is not None:
        monkeypatch.setenv("STYLIST_FALLBACK_MODELS", fallback_models)
    stylist = stylist_from_env()
    return stylist, [m.get_config()["model_id"] for m in stylist.choice_models]


def test_the_default_models_are_two_nova_models_named_by_inference_profile(monkeypatch):
    # The bare amazon.nova-2-lite-v1:0 is refused: that model has no in-region endpoint.
    stylist, ids = env_stylist(monkeypatch)
    assert ids == ["us.amazon.nova-2-lite-v1:0", "us.amazon.nova-micro-v1:0"] and stylist.timeout_s == 20


def test_a_bedrock_model_is_asked_once_and_never_waits_past_the_time_limit(monkeypatch):
    stylist, _ = env_stylist(monkeypatch)
    for model in stylist.choice_models:
        config = model.client.meta.config
        assert config.retries["total_max_attempts"] == 1 and config.read_timeout == 20
        assert model.get_config()["streaming"] is False, "streaming would need another IAM action"


def test_the_fallback_model_is_a_different_model_and_can_be_set_or_removed(monkeypatch):
    assert stylist_app.DEFAULT_FALLBACK_MODELS[0] != stylist_app.DEFAULT_MODEL
    assert env_stylist(monkeypatch, " a , ,b ")[1][1:] == ["a", "b"]
    assert env_stylist(monkeypatch, "")[1][1:] == []


def second_opinion():
    return CannedLlm("second", "segunda opinião")


def chain(first, fallback_models=None):
    """A stylist whose first model is `first`, which never answers in time, and a 0.2 s limit in all."""
    return TestClient(build_app(Stylist(first, timeout_s=0.2, fallback_models=fallback_models or (second_opinion(),)),
                                [ORIGIN]))


@pytest.mark.parametrize("body", [{"choice": CHOICE}, {"verdict": VERDICT}])
def test_a_busy_model_hands_over_to_the_next_one(body):
    r = chain(SlowLlm()).post("/style", json=body)
    assert r.json() == {"advice": "segunda opinião"}, "a model answered, so there is no fallback key"
    assert r.elapsed.total_seconds() < 1.5


def test_a_refusing_model_hands_over_too():
    assert chain(RefusingLlm()).post("/style", json={"choice": CHOICE}).json() == {"advice": "segunda opinião"}


def test_each_model_gets_its_share_of_the_time_so_a_silent_one_cannot_eat_the_rest():
    r = chain(SlowLlm(), (SlowLlm(),)).post("/style", json={"choice": CHOICE})
    assert r.json()["fallback"] is True
    assert r.elapsed.total_seconds() < 1.5


def test_a_model_that_answers_gives_no_fallback_key():
    assert client().post("/style", json={"choice": CHOICE}).json() == {"advice": CANNED_ADVICE}


@pytest.mark.parametrize("model", [SlowLlm(), RefusingLlm(), SilentLlm()])
def test_a_late_refusing_or_silent_model_gives_the_numbers_at_once(model):
    r = quick(model).post("/style", json={"choice": with_facts()})
    assert r.status_code == 200
    assert r.json() == {"fallback": True, "advice": FALLBACK + (
        " para jantar romântico, o look B leva a melhor, com adequação 73 de 100 (casual, paleta pastel). O outro ficou em 18.")}
    assert r.elapsed.total_seconds() < 2


def test_the_fallback_reads_a_verdict_too():
    r = quick(RefusingLlm()).post("/style", json={"verdict": VERDICT})
    assert r.json() == {"fallback": True, "advice": FALLBACK + " o look marcou 72 de 100 para sair hoje (esporte fino, paleta neutra)."}


def test_the_fallback_omits_what_was_never_measured():
    r = quick(SilentLlm()).post("/style", json={"choice": CHOICE})
    assert r.json()["advice"] == FALLBACK + " para jantar romântico, o look B leva a melhor, com adequação 73 de 100. O outro ficou em 18."


def three_looks(confident):
    return {"occasion": "corrida no parque", "pick": 1, "confident": confident, "margin": 0.03,
            "looks": [{"fit": 46, "level": 1.54}, {"fit": 47, "level": 1.57, "facts": {"person": 0.9, "formality": "athleisure", "palette": "bold", "shoes": 0.8}},
                      {"fit": 3, "level": 0.83}]}


def test_the_fallback_says_when_the_pick_only_just_won():
    r = quick(SilentLlm()).post("/style", json={"choice": three_looks(confident=False)})
    assert r.json()["advice"] == FALLBACK + (
        " para corrida no parque, o look B levou a melhor por pouco, 47 contra 46 (esportivo, paleta vibrante)."
        " É quase um empate: qualquer um dos dois serve.")


def test_the_fallback_names_both_looser_looks():
    r = quick(SilentLlm()).post("/style", json={"choice": three_looks(confident=True)})
    assert r.json()["advice"] == FALLBACK + (
        " para corrida no parque, o look B leva a melhor, com adequação 47 de 100 (esportivo, paleta vibrante)."
        " Os outros ficaram em 46 e 3.")


def test_when_no_look_fits_the_stylist_and_fallback_say_so():
    poor = {"occasion": "corrida no parque", "pick": 0, "confident": False, "margin": 0.30,
            "looks": [{"fit": 12, "level": 0.90, "facts": {"person": 0.9, "formality": "casual", "palette": "neutral", "shoes": 0.9}},
                      {"fit": 0, "level": 0.60, "facts": {"person": 0.9, "formality": "casual", "palette": "pastel", "shoes": 0.8}}]}
    llm = RecordingLlm()
    assert client(llm).post("/style", json={"choice": poor}).json() == {"advice": "ok"}
    text = llm.prompt
    assert "nenhum dos 2 looks combina bem" in text and "look A com 12/100" in text and "Escolhido:" not in text
    r = quick(SilentLlm()).post("/style", json={"choice": poor})
    assert r.json()["advice"] == FALLBACK + (
        " para corrida no parque, nenhum dos looks combina bem (o mais próximo foi o look A, com 12 de 100 (casual, paleta neutra))."
        " Vale procurar outra opção no guarda-roupa.")


def test_no_request_sees_an_earlier_visitors_conversation():
    llm = RecordingLlm()
    c = client(llm)
    for occasion in ("primeira festa", "segunda festa"):
        assert c.post("/style", json={"choice": {**CHOICE, "occasion": occasion}}).status_code == 200
    assert [len(messages) for messages in llm.calls] == [1, 1]
    assert "primeira festa" not in str(llm.calls[1])


def test_choices_and_verdicts_get_their_own_instruction():
    llm = RecordingLlm()
    c = client(llm)
    c.post("/style", json={"choice": CHOICE})
    c.post("/style", json={"verdict": VERDICT})
    assert llm.systems == [stylist_app.CHOICE_INSTRUCTION, stylist_app.INSTRUCTION]


def test_fast_primary_failure_passes_remaining_budget_to_fallback():
    class DelayedSecond(CannedLlm):
        async def stream(self, *args, **kwargs):
            await asyncio.sleep(0.36)
            async for event in super().stream(*args, **kwargs):
                yield event

    # Total budget 0.60s: a fixed split would give DelayedSecond 0.30s and fail; the remaining budget gives ~0.60s.
    stylist = Stylist(RefusingLlm(), timeout_s=0.60, fallback_models=(DelayedSecond("delayed", "fallback ok"),))
    r = TestClient(build_app(stylist, [ORIGIN])).post("/style", json={"verdict": VERDICT})
    assert r.json() == {"advice": "fallback ok"}


@pytest.mark.parametrize(
    "body",
    [
        {"choice": {**CHOICE, "occasion": "  \n\t  "}},
        {"verdict": {**VERDICT, "score": 101}},
        {"verdict": {**VERDICT, "score": -1}},
        {"verdict": {**VERDICT, "facts": {**VERDICT["facts"], "person": 1.1}}},
        {"verdict": {**VERDICT, "facts": {**VERDICT["facts"], "shoes": -0.1}}},
        {"choice": {**CHOICE, "looks": [{**CHOICE["looks"][0], "fit": 101}, CHOICE["looks"][1]]}},
    ],
)
def test_style_rejects_out_of_bounds_or_whitespace_inputs(body):
    assert client().post("/style", json=body).status_code == 422


def test_occasion_newlines_are_normalized_before_prompt():
    llm = RecordingLlm()
    choice = {**CHOICE, "occasion": "  jantar\nromântico  "}
    assert client(llm).post("/style", json={"choice": choice}).status_code == 200
    text = llm.prompt
    assert "Ocasião: jantar romântico\n" in text


def test_style_optional_demo_key(monkeypatch):
    monkeypatch.delenv("DEMO_KEY", raising=False)
    assert client().post("/style", json={"verdict": VERDICT}).status_code == 200

    monkeypatch.setenv("DEMO_KEY", "secret")
    assert client().post("/style", json={"verdict": VERDICT}).status_code == 401
    assert client().post("/style", json={"verdict": VERDICT}, headers={"x-demo-key": "wrong"}).status_code == 401
    assert client().post("/style", json={"verdict": VERDICT}, headers={"x-demo-key": "secret"}).status_code == 200

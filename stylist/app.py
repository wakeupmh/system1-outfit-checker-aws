"""Stylist: a Strands agent on Bedrock that turns a Verdict's or a Choice's facts into short outfit advice. Text only."""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
from typing import Any, AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from mangum import Mangum
from pydantic import BaseModel, Field, field_validator, model_validator
from strands import Agent
from strands.models import Model

INSTRUCTION = (
    "Você é um personal stylist simpático. Você recebe fatos que um modelo de visão mediu sobre o look "
    "de alguém na webcam: uma nota de estilo de 0 a 100, o nível bruto numa escala de 0 a 4, a chance "
    "de haver uma pessoa visível, o traje, a paleta de cores e a chance de os sapatos estarem visíveis. "
    "Responda em português do Brasil com 2 a 4 frases curtas de conselho concreto e gentil só sobre as "
    "roupas. Nunca comente sobre o corpo, o rosto ou a aparência da pessoa. Se provavelmente não houver "
    "uma pessoa visível, peça para a pessoa dar um passo para trás para o look aparecer."
)

CHOICE_INSTRUCTION = (
    "Você é um personal stylist simpático. Um modelo de visão avaliou 2 ou 3 looks, um de cada vez, "
    "para uma ocasião e escolheu o que mais combina. Você recebe só os fatos medidos: a ocasião, a "
    "adequação de 0 a 100 de cada look, o traje, a paleta de cores, a chance de haver uma pessoa e "
    "sapatos visíveis, qual look venceu e se a decisão foi confiante ou quase um empate. Responda em "
    "português do Brasil com 2 a 4 frases curtas explicando por que o look escolhido combina com a "
    "ocasião, usando apenas esses fatos. Chame os looks pelas letras (look A, look B, look C). Se nenhum "
    "look combinar com a ocasião (todos com adequação baixa), diga isso com bom humor e sugira o que "
    "vestir no lugar. Se foi quase um empate, diga isso e dê um critério para desempatar. Fale só das "
    "roupas, nunca do corpo, rosto ou aparência da pessoa. Se o traje e a paleta de um look não vierem "
    "na mensagem, explique só pela adequação e pela margem, sem inventar esses detalhes."
)

CANNED_ADVICE = (
    "Boa base para começar. Um acessório de destaque, como um cinto ou uma bolsa marcante, já dá foco ao visual. "
    "Sapatos que conversem com a cor da parte de cima fecham o conjunto."
)

CANNED_CHOICE_ADVICE = (
    "O look escolhido é o que mais conversa com a ocasião: o traje e a paleta estão no tom certo. "
    "Os outros funcionam, mas ficam um pouco fora do clima do programa. "
    "Um acessório simples fecha o visual."
)

MAX_OCCASION = 120

DEFAULT_MODEL = "us.amazon.nova-2-lite-v1:0"
DEFAULT_FALLBACK_MODELS = ("us.amazon.nova-micro-v1:0",)
"""Asked in turn when the model before gives no advice in time. Nova 2 Lite has no in-region endpoint, so both are
named by their US inference profile (`docs/unknowns.md`, B1)."""
TIMEOUT_S = 20
"""How long `/style` waits for Bedrock, over all its models, before it answers with the fallback."""
MAX_TOKENS = 400
LETTERS = "ABC"
# Matches web/app.js: below this fit score on every look, none suits the occasion.
NONE_FIT_MAX = 25
FORMALITY_PT = {"athleisure": "esportivo", "casual": "casual", "smart_casual": "esporte fino", "formal": "formal", "party": "festa"}
PALETTE_PT = {"neutral": "neutra", "monochrome": "monocromática", "earthy": "terrosa", "pastel": "pastel", "bold": "vibrante"}
log = logging.getLogger("stylist")


class Facts(BaseModel):
    person: float = Field(ge=0.0, le=1.0)
    formality: str
    palette: str
    shoes: float = Field(ge=0.0, le=1.0)


class Verdict(BaseModel):
    score: int = Field(ge=0, le=100)
    level: float
    facts: Facts


class Look(BaseModel):
    fit: int = Field(ge=0, le=100)
    level: float
    # /choose asks only the fit; the page adds the facts from /facts before it asks for advice, when it can.
    facts: Facts | None = None


class Choice(BaseModel):
    occasion: str = Field(min_length=1, max_length=MAX_OCCASION)
    pick: int
    confident: bool
    margin: float
    looks: list[Look] = Field(min_length=2, max_length=3)

    @field_validator("occasion", mode="before")
    @classmethod
    def _clean_occasion(cls, v):
        if isinstance(v, str):
            return " ".join(v.splitlines()).strip()
        return v

    @model_validator(mode="after")
    def _pick_is_a_look(self):
        if not 0 <= self.pick < len(self.looks):
            raise ValueError("pick must index looks")
        return self


class StyleRequest(BaseModel):
    verdict: Verdict | None = None
    choice: Choice | None = None

    @model_validator(mode="after")
    def _exactly_one(self):
        if (self.verdict is None) == (self.choice is None):
            raise ValueError("send exactly one of verdict or choice")
        return self


def describe(verdict: Verdict) -> str:
    f = verdict.facts
    return (
        f"Nota de estilo: {verdict.score}/100 (nível {verdict.level:.2f} de 4).\n"
        f"Pessoa visível: {f.person:.0%}. Traje: {FORMALITY_PT.get(f.formality, f.formality)}. "
        f"Paleta: {PALETTE_PT.get(f.palette, f.palette)}. "
        f"Sapatos visíveis: {f.shoes:.0%}."
    )


def describe_choice(choice: Choice) -> str:
    best = max(look.fit for look in choice.looks)
    if best < NONE_FIT_MAX:
        summary = (
            f"Resultado: nenhum dos {len(choice.looks)} looks combina bem com a ocasião "
            f"(melhor adequação: look {LETTERS[choice.pick]} com {best}/100)."
        )
    else:
        verdict = "confiante" if choice.confident else "quase um empate"
        summary = (
            f"Escolhido: look {LETTERS[choice.pick]} entre {len(choice.looks)} looks "
            f"(margem {choice.margin:.2f} sobre o segundo; decisão {verdict})."
        )
    lines = [f"Ocasião: {choice.occasion}", summary]
    for i, look in enumerate(choice.looks):
        line = f"Look {LETTERS[i]}: adequação {look.fit}/100."
        if look.facts:
            f = look.facts
            # The labels in Portuguese: given the identifiers, the model quoted "smart_casual" in its reply.
            line += (f" Traje: {FORMALITY_PT.get(f.formality, f.formality)}. "
                     f"Paleta: {PALETTE_PT.get(f.palette, f.palette)}. "
                     f"Pessoa visível: {f.person:.0%}. Sapatos visíveis: {f.shoes:.0%}.")
        lines.append(line)
    return "\n".join(lines)


def _details(facts: Facts | None) -> str:
    if not facts:
        return ""
    return f" ({FORMALITY_PT.get(facts.formality, facts.formality)}, paleta {PALETTE_PT.get(facts.palette, facts.palette)})"


def fallback_advice(verdict: Verdict | None, choice: Choice | None) -> str:
    """A plain reading of the numbers, for when Bedrock is late, refuses, fails or says nothing. It says so
    first, so nobody takes it for the stylist's words."""
    lead = "O estilista não respondeu a tempo, então vai a leitura dos números:"
    if choice is not None:
        won, letter = choice.looks[choice.pick], LETTERS[choice.pick]
        if max(look.fit for look in choice.looks) < NONE_FIT_MAX:
            return (f"{lead} para {choice.occasion}, nenhum dos looks combina bem "
                    f"(o mais próximo foi o look {letter}, com {won.fit} de 100{_details(won.facts)}). "
                    "Vale procurar outra opção no guarda-roupa.")
        rest = [look.fit for i, look in enumerate(choice.looks) if i != choice.pick]
        if choice.confident:
            tail = f"Os outros ficaram em {' e '.join(str(f) for f in rest)}." if len(rest) > 1 else f"O outro ficou em {rest[0]}."
            return (f"{lead} para {choice.occasion}, o look {letter} leva a melhor, com adequação {won.fit} de 100"
                    f"{_details(won.facts)}. {tail}")
        return (f"{lead} para {choice.occasion}, o look {letter} levou a melhor por pouco, {won.fit} contra "
                f"{max(rest)}{_details(won.facts)}. É quase um empate: qualquer um dos dois serve.")
    return f"{lead} o look marcou {verdict.score} de 100 para sair hoje{_details(verdict.facts)}."


class CannedLlm(Model):
    """Answers every turn with `text`, so the agent runs without an AWS account."""

    def __init__(self, model_id: str = "canned", text: str = CANNED_ADVICE):
        self.model_id = model_id
        self.text = text

    def get_config(self) -> dict[str, Any]:
        return {"model_id": self.model_id}

    def update_config(self, **model_config: Any) -> None:
        raise NotImplementedError

    def structured_output(self, *args: Any, **kwargs: Any):
        raise NotImplementedError

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs: Any) -> AsyncGenerator[dict, None]:
        yield {"messageStart": {"role": "assistant"}}
        yield {"contentBlockStart": {"start": {}}}
        yield {"contentBlockDelta": {"delta": {"text": self.text}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "end_turn"}}


def bedrock_model(model_id: str, timeout_s: float = TIMEOUT_S) -> Model:
    from botocore.config import Config
    from strands.models import BedrockModel

    # One attempt: a refusal should reach the next model at once, not wait out boto3's own retries. Not streamed,
    # because the page shows the advice whole, and so the role needs only bedrock:InvokeModel.
    return BedrockModel(
        model_id=model_id,
        streaming=False,
        max_tokens=MAX_TOKENS,
        boto_client_config=Config(connect_timeout=3, read_timeout=timeout_s, retries={"total_max_attempts": 1}),
    )


async def _ask(model: Model, instruction: str, text: str) -> str:
    # A Strands agent remembers its conversation, so each request gets a new one: no visitor's occasion reaches
    # another's prompt. No callback handler, which would print the advice to the log, and no retries of its own,
    # which back off for longer than the page waits.
    agent = Agent(model=model, system_prompt=instruction, callback_handler=None, retry_strategy=None)
    return str(await agent.invoke_async(text)).strip()


class Stylist:
    def __init__(self, model: Model, choice_model: Model | None = None, timeout_s: float = TIMEOUT_S,
                 fallback_models: tuple[Model, ...] = ()):
        """`fallback_models` are asked in turn when a model gives no advice within its share of the time."""
        self.verdict_models = (model, *fallback_models)
        self.choice_models = (choice_model or model, *fallback_models)
        self.timeout_s = timeout_s

    async def advise(self, req: StyleRequest) -> tuple[str, bool]:
        """A model's advice, and whether it is the fallback rather than a model's words."""
        choice = req.choice is not None
        models = self.choice_models if choice else self.verdict_models
        instruction = CHOICE_INSTRUCTION if choice else INSTRUCTION
        names = [m.get_config().get("model_id") for m in models]
        text = describe_choice(req.choice) if choice else describe(req.verdict)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_s
        for i, model in enumerate(models):
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            share = remaining / (len(models) - i)
            try:
                advice = await asyncio.wait_for(_ask(model, instruction, text), share)
                if advice:
                    if i:
                        log.warning("stylist: %s gave no advice in time, so %s answered", names[0], names[i])
                    return advice, False
                raise RuntimeError("the model returned no text")
            except Exception as e:
                # One busy or silent model must not eat the others' time, so each gets an even share of what's left.
                log.warning("stylist: %s gave no advice in %.1f s (%r); %s", names[i], share, e,
                            "the next model is asked" if i + 1 < len(models) else "the numbers follow")
        return fallback_advice(req.verdict, req.choice), True


def build_app(stylist: Stylist, allowed_origins: list[str], demo_key: str | None = None) -> FastAPI:
    app = FastAPI()
    # On Lambda the function URL answers CORS, and a second set of headers from here would make browsers refuse the
    # reply. So ALLOWED_ORIGINS is for local runs only.
    if allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["content-type", "x-demo-key"],
        )

    # The page calls this when a decision starts, and make warm before the talk, so a cold function is up in time.
    @app.get("/health")
    def health():
        return {"ok": True}

    @app.post("/style")
    async def style(req: StyleRequest, request: Request):
        expected = os.environ.get("DEMO_KEY", "") if demo_key is None else demo_key
        if expected:
            given = request.headers.get("x-demo-key", "")
            if not hmac.compare_digest(given.encode(), expected.encode()):
                return JSONResponse({"error": "missing or wrong x-demo-key"}, status_code=401)
        advice, fallback = await stylist.advise(req)
        return {"advice": advice, "fallback": True} if fallback else {"advice": advice}

    return app


def _fallback_models_from_env() -> tuple[str, ...]:
    names = os.environ.get("STYLIST_FALLBACK_MODELS")
    listed = DEFAULT_FALLBACK_MODELS if names is None else names.split(",")
    return tuple(name.strip() for name in listed if name.strip())


def stylist_from_env() -> Stylist:
    if os.environ.get("STYLIST_MOCK") == "1":
        return Stylist(CannedLlm(), CannedLlm(text=CANNED_CHOICE_ADVICE))
    timeout_s = float(os.environ.get("STYLIST_TIMEOUT_S") or TIMEOUT_S)
    return Stylist(bedrock_model(os.environ.get("STYLIST_MODEL") or DEFAULT_MODEL, timeout_s),
                   timeout_s=timeout_s,
                   fallback_models=tuple(bedrock_model(name, timeout_s) for name in _fallback_models_from_env()))


app = build_app(
    stylist_from_env(),
    [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()],
)
handler = Mangum(app, lifespan="off")

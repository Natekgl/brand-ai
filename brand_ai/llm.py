"""LLM clients. AnthropicLLM calls the Claude API; StubLLM is a deterministic offline stand-in for tests.

Both return (parsed_pydantic_object, meta) where meta = {model, usage, cost_usd}.
"""
import json
import re
from pathlib import Path

from . import config
from .schemas import PlannerOutput, QAReview, WriterOutput

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


def prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text()


class LLMError(RuntimeError):
    pass


def cost_usd(model: str, usage: dict) -> float:
    p = config.PRICES.get(model) or config.PRICES.get(model.split("-2")[0]) or {"in": 0, "out": 0}
    inp, out = p["in"], p["out"]
    return round((usage.get("input_tokens", 0) * inp
                  + usage.get("cache_creation_input_tokens", 0) * inp * 1.25
                  + usage.get("cache_read_input_tokens", 0) * inp * 0.10
                  + usage.get("output_tokens", 0) * out) / 1e6, 6)


def _dump(obj) -> str:
    return json.dumps(obj, default=str, indent=1)


class AnthropicLLM:
    """Claude API. Haiku 5.5 plans and reviews; Sonnet 5.5 writes (with server-side refusal fallback)."""

    def __init__(self):
        import anthropic  # imported lazily so tests don't need credentials
        self.anthropic = anthropic
        # Explicit base URL: an ANTHROPIC_BASE_URL set for other tools (e.g. a coding agent's own proxy) must not
        # redirect the app's calls. Override deliberately with BRAND_AI_ANTHROPIC_BASE_URL.
        self.client = anthropic.Anthropic(max_retries=3, timeout=120.0, base_url=config.ANTHROPIC_BASE_URL)

    def _call(self, model: str, effort: str, system: list[str], user: str, schema, max_tokens: int):
        sys_blocks = [{"type": "text", "text": s} for s in system]
        sys_blocks[-1]["cache_control"] = {"type": "ephemeral"}   # stable prefix: prompt + voice guide
        kwargs = dict(model=model, max_tokens=max_tokens, system=sys_blocks,
                      messages=[{"role": "user", "content": user}],
                      output_format=schema, output_config={"effort": effort})
        try:
            if model.startswith("claude-sonnet-5-5") or model.startswith("claude-opus-5"):
                resp = self.client.beta.messages.parse(betas=["server-side-fallback-2026-07-01"],
                                                       fallbacks="default", **kwargs)
            else:
                resp = self.client.messages.parse(**kwargs)
        except self.anthropic.APIStatusError as e:
            raise LLMError(f"{model}: API error {e.status_code}: {e.message}") from e
        except self.anthropic.APIConnectionError as e:
            raise LLMError(f"{model}: connection error: {e}") from e
        if resp.stop_reason == "refusal":
            raise LLMError(f"{model}: refused ({getattr(resp, 'stop_details', None)})")
        if resp.stop_reason == "max_tokens" or resp.parsed_output is None:
            raise LLMError(f"{model}: no parsed output (stop_reason={resp.stop_reason})")
        u = resp.usage
        usage = {k: (getattr(u, k, 0) or 0) for k in
                 ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
        return resp.parsed_output, {"model": resp.model, "usage": usage, "cost_usd": cost_usd(resp.model, usage)}

    def plan(self, ctx):
        user = _dump({"profile_brief": ctx["brief"], "allowed_types": ctx["allowed_types"],
                      "candidates": ctx["candidates"]})
        return self._call(config.PLANNER_MODEL, config.PLANNER_EFFORT, [prompt("planner")], user, PlannerOutput, 4000)

    def write(self, ctx, plan: PlannerOutput, materials: dict, feedback: list[str] | None = None):
        payload = {"profile_brief": ctx["brief"], "plan": plan.model_dump(), "source_material": materials,
                   "claim_types": sorted(ctx["disclaimers"].keys())}
        if feedback:
            payload["fix_these_issues_from_review"] = feedback
        return self._call(config.WRITER_MODEL, config.WRITER_EFFORT,
                          [prompt("writer"), "BRAND VOICE GUIDE:\n" + ctx["voice_guide"]], _dump(payload),
                          WriterOutput, 8000)

    def review(self, ctx, final_email: dict, materials: dict):
        b = ctx["brief"]
        facts = {"first_name": b["first_name"], "owned_offers": b["owned_offers"], "opted_into": b["opted_into"],
                 "top_interests": b["top_interests"]}
        payload = {"email": final_email, "source_material": materials, "known_reader_facts": facts}
        return self._call(config.QA_MODEL, config.QA_EFFORT,
                          [prompt("qa"), "BRAND VOICE GUIDE:\n" + ctx["voice_guide"]], _dump(payload), QAReview, 4000)


def _sign_off(voice_guide: str) -> str:
    m = re.search(r'[Ss]ign off as "([^"]+)"', voice_guide)
    return m.group(1) if m else "— The team"


class StubLLM:
    """Deterministic, offline. Picks the first allowed candidates and writes a templated email
    strictly from the source material. `faults` lets tests inject bad output (e.g. a hallucinated price)."""

    def __init__(self, faults: set[str] | None = None):
        self.faults = faults or set()
        self.calls = {"plan": 0, "write": 0, "review": 0}

    def _meta(self):
        return {"model": "stub", "usage": {"input_tokens": 0, "output_tokens": 0}, "cost_usd": 0.0}

    def plan(self, ctx):
        self.calls["plan"] += 1
        cand = ctx["candidates"]
        content = cand["content"][0]["id"] if cand["content"] else None
        if "pitch" in ctx["allowed_types"] and cand["offers"]:
            offer = cand["offers"][0]
            t = [x["id"] for x in cand["testimonials"] if offer["id"] in x["offer_ids"]][:1]
            out = PlannerOutput(email_type="pitch", primary_kb_item_id=content, offer_id=offer["id"],
                                testimonial_ids=t, angle=f"Invite to {offer['name']}", rationale="stub",
                                cta_rationale="stub")
        else:
            out = PlannerOutput(email_type="value", primary_kb_item_id=content, offer_id=None, testimonial_ids=[],
                                angle=f"Teach: {cand['content'][0]['title'] if content else 'n/a'}", rationale="stub",
                                cta_rationale="stub")
        if "bad_id" in self.faults:
            out.offer_id = "does_not_exist"
            out.email_type = "pitch"
        return out, self._meta()

    def write(self, ctx, plan, materials, feedback=None):
        self.calls["write"] += 1
        name = ctx["brief"]["first_name"] or "there"
        item = materials.get("content")
        offer = materials.get("offer")
        lines = [f"Hi {name},", ""]
        used, claims, cta = [], [], None
        if item:
            used.append(item["id"])
            if re.search(r"\$\d|\d\s?%", item["body"]):
                claims.append({"text": item["body"], "claim_type": "results_claim"})
            lines += [f"Since you've been working on {', '.join(t.replace('_', ' ') for t in item['topics'])}, "
                      f"here's one idea from \"{item['title']}\":", "", item["body"], ""]
            if item.get("url"):
                lines += [f"Full breakdown: {item['url']}", ""]
        for t in materials.get("testimonials", []):
            used.append(t["id"])
            lines += [t["body"], ""]
            claims.append({"text": t["body"], "claim_type": "testimonial"})
            if "$" in t["body"]:
                claims.append({"text": t["body"], "claim_type": "income_claim"})
        if offer:
            price = offer["price"]
            if "hallucinated_price" in self.faults:
                price = price + 100
            price_txt = "free" if price == 0 else f"${price:,.0f}"
            cta = offer["cta_url"] or None
            lines += [f"If you want help applying this, {offer['name']} ({price_txt}) is built for "
                      f"{offer['who_for'][0].lower() + offer['who_for'][1:]}."] + \
                     ([f"Details here: {cta}"] if cta else []) + [""]
        if "unknown_url" in self.faults:
            lines += ["Also see https://evil.example.net/x", ""]
        lines += ["Try it this week: pick one part of this, block 30 minutes on your calendar, and apply it to "
                  "the next lead or client conversation you have. Small reps beat big plans.", "",
                  "Reply and tell me where you're stuck. I read every reply.", "", _sign_off(ctx.get("voice_guide", ""))]
        subject = (f"{name}: {item['title'].split(': ', 1)[-1]}" if item else f"{name}, a quick idea")
        if offer:
            subject = f"{name}, about {offer['name']}"
        out = WriterOutput(subject=subject[:70], preheader="One thing you can use today", body_text="\n".join(lines),
                           claims=claims, cta_url=cta, used_kb_item_ids=used,
                           used_offer_id=offer["id"] if offer else None)
        return out, self._meta()

    def review(self, ctx, final_email, materials):
        self.calls["review"] += 1
        if "qa_fail" in self.faults:
            return QAReview(passed=False, issues=["stub: forced failure"]), self._meta()
        return QAReview(passed=True, issues=[]), self._meta()


class BudgetExhausted(RuntimeError):
    pass


class BudgetLLM:
    """Wraps an LLM client and refuses any call that could take total spend past `max_usd`.

    Before each call it reserves the most that step has cost so far (or a conservative default), so the cap holds
    even for the call that would cross it. `spent_before` lets the cap cover earlier runs (e.g. all live spend
    already recorded in ai_decisions), so a $2 test budget is $2 in total, not $2 per invocation.
    """
    DEFAULT_RESERVE = {"plan": 0.02, "write": 0.15, "review": 0.02}

    def __init__(self, inner, max_usd: float, spent_before: float = 0.0):
        self.inner, self.max_usd = inner, max_usd
        self.spent_before, self.spent = spent_before, 0.0
        self.max_seen = {}
        self.calls = 0

    @property
    def total(self) -> float:
        return self.spent_before + self.spent

    def _guard(self, step, fn, *a, **kw):
        reserve = max(self.max_seen.get(step, 0) * 1.5, self.DEFAULT_RESERVE[step])
        if self.total + reserve > self.max_usd:
            raise BudgetExhausted(f"budget ${self.max_usd:.2f}: spent ${self.total:.4f}, "
                                  f"next {step} call may cost up to ${reserve:.3f}")
        out, meta = fn(*a, **kw)
        self.calls += 1
        self.spent += meta["cost_usd"]
        self.max_seen[step] = max(self.max_seen.get(step, 0), meta["cost_usd"])
        return out, meta

    def plan(self, ctx):
        return self._guard("plan", self.inner.plan, ctx)

    def write(self, ctx, plan, materials, feedback=None):
        return self._guard("write", self.inner.write, ctx, plan, materials, feedback)

    def review(self, ctx, final_email, materials):
        return self._guard("review", self.inner.review, ctx, final_email, materials)

"""Central decision engine (dry run): eligibility -> brief -> candidates -> plan -> write -> QA -> pending draft.

Never sends, never writes to the CRM. Each contact is handled with: reads (no transaction), LLM calls
(no transaction), then ONE short transaction that stores decisions + the draft.
"""
import hashlib
import json
from datetime import datetime

import psycopg
from psycopg.types.json import Jsonb

from . import db, qa, retrieval, state
from .llm import BudgetExhausted
from .schemas import PlannerOutput


class PlanInvalid(ValueError):
    pass


def validate_plan(p: PlannerOutput, ctx: dict) -> None:
    cand = ctx["candidates"]
    content_ids = {c["id"] for c in cand["content"]}
    offer_ids = {o["id"] for o in cand["offers"]}
    testi_ids = {t["id"] for t in cand["testimonials"]}
    if p.email_type not in ctx["allowed_types"]:
        raise PlanInvalid(f"email_type {p.email_type} not allowed ({ctx['allowed_types']})")
    if p.primary_kb_item_id is not None and p.primary_kb_item_id not in content_ids:
        raise PlanInvalid(f"unknown content id {p.primary_kb_item_id}")
    if p.offer_id is not None and p.offer_id not in offer_ids:
        raise PlanInvalid(f"offer {p.offer_id} is not an eligible candidate")
    if not set(p.testimonial_ids) <= testi_ids or len(p.testimonial_ids) > 1:
        raise PlanInvalid(f"bad testimonial ids {p.testimonial_ids}")
    if p.email_type == "value" and (p.primary_kb_item_id is None or p.offer_id is not None):
        raise PlanInvalid("value email needs primary_kb_item_id and no offer")
    if p.email_type == "pitch" and p.offer_id is None:
        raise PlanInvalid("pitch email needs offer_id")


def materials_for(p: PlannerOutput, ctx: dict) -> dict:
    cand = ctx["candidates"]
    return {
        "content": next((c for c in cand["content"] if c["id"] == p.primary_kb_item_id), None),
        "offer": next((o for o in cand["offers"] if o["id"] == p.offer_id), None),
        "testimonials": [t for t in cand["testimonials"] if t["id"] in p.testimonial_ids],
    }


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def draft_one(conn, run_id, row: dict, as_of: datetime, llm) -> dict:
    ctx = retrieval.build_context(conn, row["contact_id"], as_of, row["cadence_state"], row["local_date"])
    if not ctx["candidates"]["content"] and not ctx["candidates"]["offers"]:
        return {"status": "skipped_no_candidates"}
    decisions = []
    ih = _hash({"brief": ctx["brief"], "cand": ctx["candidates"]})

    plan = None
    for attempt in range(2):
        p, meta = llm.plan(ctx)
        try:
            validate_plan(p, ctx)
            plan = p
            decisions.append(("planner", meta, p.model_dump(), None))
            break
        except PlanInvalid as e:
            decisions.append(("planner", meta, {**p.model_dump(), "rejected": str(e)}, None))
    if plan is None:
        _store(conn, run_id, row, ctx, ih, decisions, draft=None)
        return {"status": "plan_invalid"}

    mats = materials_for(plan, ctx)
    feedback, final = None, None
    for attempt in range(2):
        w, wmeta = llm.write(ctx, plan, mats, feedback)
        wd = w.model_dump()
        claim_types = qa.required_claim_types(wd["claims"], plan.testimonial_ids, wd["body_text"], mats.get("offer"))
        body = qa.assemble(wd["body_text"], claim_types, ctx["disclaimers"])
        code_issues = qa.check(writer=wd, final_body=body, plan=plan.model_dump(), ctx=ctx, materials=mats)
        # the reviewer judges what the reader sees; the system's own tracking marker is not part of that
        visible = body.split("\n<!-- ref:")[0]
        review, rmeta = llm.review(ctx, {"subject": wd["subject"], "preheader": wd["preheader"], "body": visible,
                                       "declared_claims": wd["claims"], "disclaimers_appended": claim_types}, mats)
        issues = code_issues + [f"reviewer: {i}" for i in (review.issues if not review.passed else [])]
        decisions.append(("writer", wmeta, wd, None))
        decisions.append(("qa", rmeta, {"code_issues": code_issues, "review": review.model_dump()}, None))
        final = (wd, body, issues)
        if not issues:
            break
        feedback = issues
    wd, body, issues = final
    draft = {"email_type": plan.email_type, "angle": plan.angle, "subject": wd["subject"],
             "preheader": wd["preheader"], "body_text": body, "claims": wd["claims"],
             "used_kb_item_ids": wd["used_kb_item_ids"], "used_offer_id": wd["used_offer_id"],
             "qa_status": "passed" if not issues else "failed",
             "qa_result": {"issues": issues, "attempts": len([d for d in decisions if d[0] == "writer"])}}
    stored = _store(conn, run_id, row, ctx, ih, decisions, draft)
    return {"status": "drafted" if stored else "duplicate_slot", "qa_status": draft["qa_status"]}


def _store(conn, run_id, row, ctx, ih, decisions, draft) -> bool:
    try:
        with db.tx(conn):
            for step, meta, out, _ in decisions:
                db.execute(conn, """insert into app.ai_decisions (run_id, contact_id, slot_date, step, model, input_hash,
                                        candidates, output, usage, cost_usd) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                           (run_id, row["contact_id"], row["local_date"], step, meta["model"], ih,
                            Jsonb(ctx["candidates"]) if step == "planner" else None, Jsonb(out),
                            Jsonb(meta["usage"]), meta["cost_usd"]))
            if draft is None:
                return False
            d = db.fetchone(conn, """insert into app.drafts (contact_id, run_id, slot_date, email_type, angle, subject,
                                         preheader, body_text, claims, used_kb_item_ids, used_offer_id, qa_status, qa_result)
                                     values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                            (row["contact_id"], run_id, row["local_date"], draft["email_type"], draft["angle"],
                             draft["subject"], draft["preheader"], draft["body_text"], Jsonb(draft["claims"]),
                             draft["used_kb_item_ids"], draft["used_offer_id"], draft["qa_status"],
                             Jsonb(draft["qa_result"])))
            db.audit(conn, "ai", "draft_created", "draft", str(d["id"]),
                     {"qa_status": draft["qa_status"], "email_type": draft["email_type"]})
        return True
    except psycopg.errors.UniqueViolation:
        return False


def sample_contacts(conn, per_persona: dict[str, int]) -> list:
    """Stratified test sample: the first N non-holdout contacts of each persona (by GHL id, deterministic)."""
    ids = []
    for persona, n in per_persona.items():
        ids += [r["id"] for r in db.fetchall(conn, """select id from app.contacts where persona = %s and not holdout
                                                      order by ghl_contact_id limit %s""", (persona, n))]
    return ids


def run_daily(conn, as_of: datetime, llm, limit: int | None = None, only_contacts: list | None = None) -> dict:
    ctl = db.controls(conn)
    if ctl["emergency_stop"] or not ctl["ai_enabled"]:
        db.audit(conn, "system", "run_blocked", "run", None,
                 {"emergency_stop": ctl["emergency_stop"], "ai_enabled": ctl["ai_enabled"]})
        return {"status": "blocked", "drafted": 0}
    run = db.fetchone(conn, "insert into app.runs (workflow, as_of) values ('daily_drafts', %s) returning id", (as_of,))
    state.rebuild_all(conn, as_of)
    cap = min(limit or ctl["max_daily_drafts"], ctl["max_daily_drafts"])
    if only_contacts is not None:
        rows = db.fetchall(conn, """select * from app.contact_cadence(%s) where eligible and contact_id = any(%s)
                                    order by contact_id limit %s""", (as_of, only_contacts, cap))
    else:
        rows = db.fetchall(conn, "select * from app.contact_cadence(%s) where eligible order by contact_id limit %s",
                           (as_of, cap))
    counts = {"eligible": len(rows), "drafted": 0, "qa_failed": 0, "skipped": 0, "errors": 0}
    errors = []
    for r in rows:
        if db.controls(conn)["emergency_stop"]:   # can be pulled mid-run
            errors.append({"stop": "emergency_stop raised mid-run"})
            break
        try:
            res = draft_one(conn, run["id"], r, as_of, llm)
        except BudgetExhausted as e:   # spend cap reached: stop the whole run (decisions so far are not stored)
            errors.append({"stop": f"budget: {e}"})
            counts["stopped_by_budget"] = True
            break
        except Exception as e:  # one bad contact must not stop the run
            counts["errors"] += 1
            errors.append({"contact_id": str(r["contact_id"]), "error": f"{type(e).__name__}: {e}"})
            continue
        if res["status"] == "drafted":
            counts["drafted"] += 1
            counts["qa_failed"] += res["qa_status"] == "failed"
        else:
            counts["skipped"] += 1
    db.execute(conn, "update app.runs set finished_at=now(), counts=%s, errors=%s where id=%s",
               (Jsonb(counts), Jsonb(errors), run["id"]))
    out = {"status": "ok", "run_id": str(run["id"]), **counts, "error_details": errors[:5]}
    if hasattr(llm, "total"):
        out["spend_usd"] = {"this_run": round(llm.spent, 4), "total_including_earlier": round(llm.total, 4),
                            "cap": llm.max_usd}
    return out

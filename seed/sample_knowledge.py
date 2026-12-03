"""SAMPLE knowledge for the demo tenant: a fictional coaching business ("Northstar Growth").
Every price, offer and testimonial here is placeholder data. Replace with your real Notion content (Milestone 2).
"""

OFFERS = [
    {
        "id": "strategy_call", "name": "Free Growth Strategy Call", "price": 0,
        "who_for": "Coaches and consultants doing $5k-$50k/month who want a plan to add clients",
        "offer_stack": ["45-minute call with a senior strategist", "Custom 90-day acquisition plan"],
        "eligibility_rules": {"excludes_owned_any": ["inner_circle"], "min_engagement": 2},
        "topics": ["lead_gen", "sales_calls", "offer_design"],
        "cta_url": "https://example.com/book-call",
    },
    {
        "id": "client_accelerator", "name": "Client Accelerator Course", "price": 497,
        "who_for": "Newer coaches who need their first consistent lead flow",
        "offer_stack": ["8-module course", "Ad and DM script library", "Weekly group Q&A for 6 weeks"],
        "eligibility_rules": {"excludes_owned_any": ["client_accelerator", "scale_group", "inner_circle"]},
        "topics": ["lead_gen", "ads", "offer_design"],
        "cta_url": "https://example.com/accelerator",
    },
    {
        "id": "scale_group", "name": "Scale Group Coaching", "price": 1997,
        "who_for": "Coaches with a proven offer who want to scale past $20k/month",
        "offer_stack": ["12 weeks of group coaching", "Sales call reviews", "Hiring SOP pack"],
        "eligibility_rules": {"excludes_owned_any": ["scale_group", "inner_circle"], "min_engagement": 3},
        "topics": ["sales_calls", "hiring", "ads"],
        "cta_url": "https://example.com/scale",
    },
    {
        "id": "inner_circle", "name": "Inner Circle Mastermind", "price": 12000,
        "who_for": "Established business owners above $50k/month (application only)",
        "offer_stack": ["Quarterly in-person mastermind", "Private community", "1:1 advisory calls"],
        "eligibility_rules": {"requires_owned_any": ["client_accelerator", "scale_group"],
                              "excludes_owned_any": ["inner_circle"]},
        "topics": ["hiring", "mindset", "offer_design"],
        "cta_url": "https://example.com/inner-circle",
    },
]

KB = [
    # free content
    ("yt_lead_magnet", "free_content", "YouTube: The 1-page lead magnet that books calls", "https://example.com/yt/lead-magnet",
     "A one-page checklist beats a 40-page ebook. Solve one painful problem fast, then invite a call. Keep the opt-in to email only.",
     ["lead_gen", "offer_design"], []),
    ("yt_ad_hooks", "free_content", "YouTube: 5 ad hooks for coaches", "https://example.com/yt/ad-hooks",
     "Lead with the outcome and the timeframe your client cares about. Test three hooks per creative. Kill losers after 1,000 impressions.",
     ["ads", "lead_gen"], ["client_accelerator"]),
    ("blog_sales_call", "free_content", "Blog: The 4-part sales call framework", "https://example.com/blog/sales-call",
     "Diagnose, prescribe, price, close. Spend 70% of the call on diagnosis. Ask about the cost of doing nothing before you present price.",
     ["sales_calls"], ["scale_group"]),
    ("blog_pricing", "free_content", "Blog: How to price a high-ticket offer", "https://example.com/blog/pricing",
     "Price on the value of the outcome, not your hours. Anchor with your highest tier. Offer a payment plan instead of a discount.",
     ["offer_design"], ["client_accelerator"]),
    ("li_hiring", "free_content", "LinkedIn newsletter: Your first hire should be a setter", "https://example.com/li/first-hire",
     "A setter buys back your calendar. Write the SOP before you hire, pay base plus commission, and review recordings weekly.",
     ["hiring", "sales_calls"], ["scale_group"]),
    ("li_mindset", "free_content", "LinkedIn newsletter: CEO time vs. operator time", "https://example.com/li/ceo-time",
     "Block two mornings a week for CEO work: offer, hiring, partnerships. Protect them like client calls.",
     ["mindset", "hiring"], ["inner_circle"]),
    ("yt_dm_scripts", "free_content", "YouTube: DM scripts that don't feel salesy", "https://example.com/yt/dm-scripts",
     "Open with context, ask one question, and give before you ask. Move to a call only after they describe the problem in their words.",
     ["lead_gen", "sales_calls"], ["client_accelerator"]),
    ("sop_follow_up", "sop", "SOP: 5-touch follow-up after a no-show", "https://example.com/sop/no-show",
     "Touch 1 within 10 minutes by SMS, touch 2 by email the same day, touch 3 a value video at 48 hours, touch 4 a reschedule link, touch 5 a breakup email.",
     ["sales_calls"], ["scale_group"]),
    ("sop_ad_testing", "sop", "SOP: Weekly ad testing rhythm", "https://example.com/sop/ad-testing",
     "Monday launch 3 new hooks, Thursday cut anything above target cost per lead, Sunday review booked-call rate by ad.",
     ["ads"], ["client_accelerator", "scale_group"]),
    ("lm_offer_checklist", "lead_magnet", "Lead magnet: Irresistible Offer Checklist", "https://example.com/lm/offer-checklist",
     "12-point checklist to tighten your offer: one avatar, one painful problem, one promised outcome with a timeframe.",
     ["offer_design"], []),
    ("lm_ads_calculator", "lead_magnet", "Lead magnet: Ad Budget Calculator", "https://example.com/lm/ads-calculator",
     "Work back from booked calls needed to daily ad spend using your close rate and cost per lead.",
     ["ads", "lead_gen"], []),
    # testimonials (claims!)
    ("t_maria", "testimonial", "Maria, business coach", None,
     "Maria went from 2 to 9 booked calls a week in 6 weeks after rebuilding her lead magnet in the Client Accelerator.",
     ["lead_gen", "offer_design"], ["client_accelerator"]),
    ("t_dev", "testimonial", "Dev, fitness coach", None,
     "Dev grew from $8,000 to $21,000 per month in one quarter of Scale Group Coaching by hiring his first setter.",
     ["hiring", "sales_calls"], ["scale_group"]),
    ("t_aisha", "testimonial", "Aisha, consultant", None,
     "Aisha cut her cost per lead from $42 to $17 using the weekly ad testing rhythm.",
     ["ads"], ["client_accelerator"]),
    ("t_tom", "testimonial", "Tom, agency owner", None,
     "Tom says the Inner Circle helped him step out of delivery and focus on CEO work two days a week.",
     ["mindset", "hiring"], ["inner_circle"]),
]

DISCLAIMERS = {
    "income_claim": "Earnings and income figures are not typical and are not a guarantee. Your results depend on your effort, experience and market.",
    "testimonial": "Testimonials reflect individual experiences. Individual results vary and are not guaranteed.",
    "results_claim": "Results described are examples, not promises. Outcomes vary by business.",
}

VOICE_GUIDE = """Voice: direct, warm, practical. Talk like a coach who has done it, not a marketer.
- Short paragraphs (1-3 sentences). Plain words. No hype, no exclamation-mark stacks.
- Open with something specific to the reader (what they read, clicked or are working on), never "I hope this finds you well".
- Every email gives one useful idea they can apply today, even when it pitches.
- Pitches are invitations, not pressure: one clear call to action, no fake scarcity, no countdowns.
- Sign off as "— The Northstar team".
"""

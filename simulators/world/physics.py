"""Hidden mechanics of the simulated world.

Used by the data generator and (later) by the actions simulator to play out what an executed
action changes. This module is simulator-side only: ops code and agents must never import it
(tests/test_isolation.py). Nothing here is served by any API.
"""

from datetime import date, datetime, timedelta

# Calendar
START = date(2026, 4, 6)            # Monday, week 1
DAYS = 119                           # 17 weeks
END = START + timedelta(days=DAYS - 1)   # 2026-08-02
NOW0 = datetime(2026, 7, 6, 7, 0)    # scenario "now": start of week 14 (13 weeks of history)
WINDOW_START_H = 8                   # promised arrival window starts 08:00
WINDOW_HOURS = 8

REGIONS = [
    ("RGN-01", "Northgate"), ("RGN-02", "Eastfield"), ("RGN-03", "Southmere"),
    ("RGN-04", "Westbrook"), ("RGN-05", "Riverside"), ("RGN-06", "Hillcrest"),
    ("RGN-07", "Oakhaven"), ("RGN-08", "Lakeview"),
]

VERTICALS = {
    "lawn_care": "Lawn care",
    "landscaping": "Landscaping",
    "seasonal_cleanup": "Seasonal cleanup",
}

# code: (vertical, name, standard duration hours, base price USD)
SERVICE_TYPES = {
    "mow":          ("lawn_care", "Lawn mowing", 1.0, 55.0),
    "edge_trim":    ("lawn_care", "Edging and trimming", 0.75, 45.0),
    "fertilize":    ("lawn_care", "Fertilization", 0.75, 70.0),
    "aerate":       ("lawn_care", "Core aeration", 2.0, 130.0),
    "hedge_trim":   ("landscaping", "Hedge trimming", 1.5, 95.0),
    "mulch":        ("landscaping", "Mulch installation", 2.0, 150.0),
    "yard_cleanup": ("seasonal_cleanup", "Yard cleanup", 2.5, 175.0),
}
BASE_COMMISSION = 0.25

# Claim behaviour
BASE_CLAIM_MEAN_H = 5.0          # mean hours from offer to claim when supply is ample
REF_PAYOUT_PER_HOUR = 45.0       # Pros' reference payout per hour
ATTRACT_EXPONENT = 4.0           # how sharply claim speed falls when payout/hour is below reference
TIGHTNESS_K = 6.0                # claim slows as open eligible slots shrink: x(1 + K/(slots+1))
RETRY_H = 12.0                   # if no eligible Pro has room, the job is re-offered after this

# Base rates (per job)
P_CUSTOMER_RESCHEDULE = 0.03
P_CUSTOMER_CANCEL = 0.03
P_PRO_RESCHEDULE = 0.025
P_WEATHER_RESCHEDULE = 0.65      # on a severe-alert day
P_LATE_BASE = 0.025
P_LATE_OVERBOOKED = 0.30         # extra when the Pro is booked above stated capacity that day
P_LATE_ADVISORY = 0.06
P_QUALITY_BASE = 0.015
P_QUALITY_OVERBOOKED = 0.15
P_QUALITY_NEW_PRO = 0.03         # first 21 days after onboarding
P_QUALITY_W2 = 0.008
ONSITE_OVERBOOKED_FACTOR = 0.70

# Retention
CUSTOMER_WEEKLY_CHURN = 0.010
P_CHURN_AFTER_FAILURE = 0.30     # extra churn chance after each customer-visible failure
PRO_WEEKLY_CHURN = 0.008
PRO_LOW_EARNER_MULT = 3.0        # weekly churn multiplier for bottom-quartile earners

# True effects of interventions (used by the actions simulator; graded by eval)
TRUE_EFFECTS = {
    "offer_incentive": {
        "description": "Claim-time mean is divided by (1 + k * amount / payout), capped",
        "k": 3.0,
        "max_speedup": 3.0,
    },
    "reassign_job": {
        "description": "Late and quality risk follow the new Pro's load and latent rates",
    },
    "contact_customer": {
        "description": "Before a severe-weather day, proactive contact converts would-be customer cancellations into reschedules",
        "cancel_reduction": 0.6,
    },
    "contact_pro": {
        "description": "Generic nudge to the assigned Pro: no effect (planted null)",
        "effect": 0.0,
    },
}


def window_start(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, WINDOW_START_H)


def payout_per_hour(payout: float, service_type: str) -> float:
    return payout / SERVICE_TYPES[service_type][2]


def attract_mult(payout: float, service_type: str) -> float:
    """Multiplier on mean claim time: 1 when payout/hour >= reference, larger below it."""
    ratio = REF_PAYOUT_PER_HOUR / payout_per_hour(payout, service_type)
    return max(1.0, ratio) ** ATTRACT_EXPONENT


def tightness_mult(open_slots: int) -> float:
    return 1.0 + TIGHTNESS_K / (open_slots + 1)


def next_workday(d: date, step: int = 1) -> date:
    n = d + timedelta(days=step)
    while n.weekday() == 6:      # no Sunday service
        n += timedelta(days=1)
    return n

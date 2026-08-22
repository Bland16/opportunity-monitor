"""Build the single-file prototype: inline every sprite, inject a demo feed.

    python tools/build_prototype.py [-o proto/prototype.html]

Sprites are base64 data URIs because the page must survive a strict CSP with no
external hosts (GitHub Pages, or an Artifact). Nav icons are reused from the
existing icon set rather than authored separately.
"""

from __future__ import annotations

import argparse
import base64
import glob
import json
import os

TEMPLATE = "proto/index.template.html"

#: Icon reused for each bottom-nav slot, so no new art is required.
NAV_ICONS = {
    "ic-nav-deck": "icons/fresh",
    "ic-nav-match": "icons/match",
    "ic-nav-app": "icons/applied",
    "ic-nav-coll": "icons/gap",
}


def load_sprites(root: str = "assets/sprites") -> dict[str, str]:
    """Return ``{"group/name": "data:image/png;base64,..."}`` for every sprite."""
    out: dict[str, str] = {}
    for path in glob.glob(os.path.join(root, "*", "*.png")):
        group = os.path.basename(os.path.dirname(path))
        name = os.path.splitext(os.path.basename(path))[0]
        if name.startswith(("PREVIEW", "ALL_")):
            continue
        with open(path, "rb") as fh:
            out[f"{group}/{name}"] = "data:image/png;base64," + base64.b64encode(fh.read()).decode()
    for alias, target in NAV_ICONS.items():
        if target in out:
            out[alias] = out[target]
    return out


# --- demo feed -------------------------------------------------------------
# Companies are real, verified board slugs (SPEC §4.5); everything else is
# fabricated so the prototype exercises every card state.

_CARDS = [
    ("Anduril Industries", "Mechatronics Engineer Intern — Summer 2027", "hardware",
     0.08, 87, 74, ["mechatronics", "robotics", "CAD", "Costa Mesa"], "hot",
     "Build and test electromechanical prototypes for autonomous systems. You'll own "
     "subassemblies end to end: CAD, tolerance analysis, fab coordination, and bring-up. "
     "Requires US person status for ITAR."),
    ("Skydio", "Firmware Engineer, Flight Controls (Intern)", "hardware",
     0.6, 84, 68, ["firmware", "embedded", "C++", "controls"], "hot",
     "Work on the flight control stack for autonomous drones. Real-time embedded C++, "
     "sensor fusion, and a lot of time on a bench with an oscilloscope."),
    ("Zoox", "Hardware Test Engineering Intern", "hardware",
     2.4, 71, 61, ["hardware", "test", "PCB", "Foster City"], "fresh",
     "Design and run validation tests for robotaxi compute and sensor hardware. "
     "You'll write test automation and interpret a lot of failure data."),
    ("Formlabs", "Mechanical Engineering Intern", "hardware",
     4.1, 66, 70, ["mechanical", "CAD", "SolidWorks", "Somerville MA"], "fresh",
     "Somerville-based. Prototype mechanisms for next-generation 3D printers — "
     "design, print, break, iterate. Heavy SolidWorks."),
    ("Stripe", "Software Engineer Intern, Infrastructure", "jobs",
     0.3, 79, 55, ["backend", "distributed systems", "Go"], "hot",
     "Work on the systems that move money. Expect real production ownership and a "
     "codebase where correctness genuinely matters."),
    ("Figure", "Robotics Software Intern — Manipulation", "hardware",
     1.2, 82, 58, ["ROS2", "robotics", "Python", "manipulation"], "fresh",
     "Humanoid manipulation. Motion planning, grasp synthesis, and closed-loop control "
     "on real hardware, not just in simulation."),
    ("Saronic", "Embedded Systems Intern", "hardware",
     6.8, 63, 64, ["embedded", "C", "maritime", "Austin"], "warm",
     "Autonomous surface vessels. Low-level firmware for power and navigation systems, "
     "with sea trials you can actually attend."),
    ("Analog Devices", "Applications Engineering Co-op — Wilmington MA", "hardware",
     11.0, 58, 66, ["analog", "signals", "lab", "Wilmington MA"], "warm",
     "Support customers designing with precision analog parts. Bench characterization, "
     "reference designs, and a lot of datasheet reading."),
    ("MIT Lincoln Laboratory", "Summer Research — Autonomous Systems", "research",
     None, 54, 62, ["research", "autonomy", "Lexington MA", "clearance"], "undated",
     "Summer research position in autonomous systems. US citizenship required; "
     "the group works on sensing and control for unmanned platforms."),
    ("NSF ETAP", "REU — Robotics & Intelligent Systems", "research",
     None, 61, 57, ["REU", "robotics", "funded", "deadline soon"], "undated",
     "Ten-week funded undergraduate research experience. Stipend plus housing. "
     "Application deadline is approaching."),
    ("Apptronik", "Controls Engineering Intern", "hardware",
     3.3, 76, 63, ["controls", "state estimation", "Austin"], "fresh",
     "Humanoid robot controls. Implement and tune whole-body controllers, work with "
     "state estimation, and see it walk."),
    ("Boston Dynamics", "Mechanical Design Intern", "hardware",
     0.9, 88, 72, ["mechanical", "CAD", "Waltham MA", "robotics"], "hot",
     "Referral from FSAE alum. Mechanism design for legged robots — the actual dream "
     "posting. Waltham, 25 minutes from campus."),
]

#: Extracted requirements per demo card (SPEC §9.2 does this from the posting
#: text); `have` is the match against the demo profile's skills.
_REQS = {
 0:[("Solid mechanical CAD (SolidWorks / NX)",1),("Tolerance & GD&T fundamentals",1),
    ("Hands-on fabrication and bring-up",1),("US person status (ITAR)",1),
    ("Motion control / actuator selection",0)],
 1:[("Embedded C++ on real-time targets",1),("Sensor fusion / state estimation",0),
    ("Bench debugging with a scope",1),("3+ years experience",0)],
 2:[("Test automation in Python",1),("PCB-level debug",1),
    ("Statistical analysis of failure data",0)],
 3:[("SolidWorks, daily",1),("Rapid prototyping / 3D printing",1),
    ("Mechanism design",1),("DFM for injection molding",0)],
 4:[("A systems language (Go, Rust, C++)",1),("Distributed systems fundamentals",0),
    ("Production ownership mindset",1)],
 5:[("ROS2",0),("Motion planning",0),("Python + C++",1),("Real hardware experience",1)],
 6:[("Embedded C",1),("Power electronics basics",0),("Willing to travel for sea trials",1)],
 7:[("Analog circuit fundamentals",1),("Lab bench instrumentation",1),
    ("Reading datasheets closely",1),("SPICE simulation",0)],
 8:[("US citizenship",1),("Autonomy or controls coursework",1),("Clearance eligibility",1)],
 9:[("Sophomore or junior standing",1),("Robotics coursework",1),("Faculty recommendation",0)],
 10:[("Controls theory (PID, LQR)",1),("State estimation",0),("C++ on embedded targets",1)],
 11:[("Mechanism design for legged robots",1),("SolidWorks",1),
     ("FEA / structural analysis",0),("Machine shop experience",1)],
}

_URLS = {
 0:"https://boards.greenhouse.io/andurilindustries/jobs/4712083007",
 1:"https://jobs.ashbyhq.com/skydio/8f21c3a4-firmware-flight-controls",
 2:"https://jobs.lever.co/zoox/9c4b21e7-hardware-test-intern",
 3:"https://boards.greenhouse.io/formlabs/jobs/6118842003",
 4:"https://boards.greenhouse.io/stripe/jobs/5901772004",
 5:"https://boards.greenhouse.io/figureai/jobs/4402117006",
 6:"https://jobs.ashbyhq.com/saronic/2a77d901-embedded-systems-intern",
 7:"https://careers.analog.com/job/applications-co-op-wilmington",
 8:"https://careers.ll.mit.edu/job/summer-research-autonomous-systems",
 9:"https://etap.nsf.gov/award/opportunity/robotics-intelligent-systems",
 10:"https://boards.greenhouse.io/apptronik/jobs/4998210007",
 11:"https://bostondynamics.wd1.myworkdayjobs.com/Boston_Dynamics/job/mech-design-intern",
}

_DEMO_TWEAKS = {
    # index: extra fields
    11: {"origin": "manual", "warmth": "referred", "referral": True, "lane": None},
    9: {"urgency": 0.8, "days_left": 4, "ttl_days": 21},
    6: {"lane": "boundary"},
    7: {"lane": "blind"},
    2: {"still_live": False},
}


def demo_feed() -> dict:
    """Build a feed that exercises every card state the UI must render."""
    deck = []
    for i, (company, title, cat, age, interest, fit, tags, status, desc) in enumerate(_CARDS):
        card = {
            "id": f"demo{i:02d}",
            "company": company, "title": title, "description": desc,
            "categories": [cat], "primary_category": cat,
            "tags": tags,
            "age_days": age,
            "date_source": "source" if age is not None else "first_seen",
            "status": status,
            "statusIcon": {"hot": "hot", "fresh": "fresh", "warm": "fresh",
                           "undated": "cooling"}[status],
            "interest_pct": interest, "fit_pct": fit,
            "days_left": None, "ttl_days": 21, "urgency": 0,
            "portrait_index": (i * 5 + 3) % 28 if cat != "hardware" else 14 + (i % 14),
            "origin": "scraped", "lane": None, "referral": False,
            "warmth": None, "still_live": True,
            "apply_url": _URLS.get(i),
            "requirements": [{"text": t, "have": bool(h)} for t, h in _REQS.get(i, [])],
        }
        card.update(_DEMO_TWEAKS.get(i, {}))
        deck.append(card)

    return {
        "generated_at": "2026-08-21T16:40:00Z",
        "deck": deck,
        "nudges": [
            {"title": "Follow-up due", "action": "DRAFT EMAIL",
             "body": "Skydio said they would decide by the 18th. That was 3 days ago."},
            {"title": "Exfling forming", "action": "APPLY NOW",
             "body": "You saved Zoox 4 days ago and have not applied. One day left."},
            {"title": "You owe someone", "action": "MARK DONE",
             "body": "You told the Boston Dynamics alum you would send your resume."},
            {"title": "Interview Thursday", "action": "OPEN PREP",
             "body": "Formlabs onsite, Sep 4 at 10:00 — they said 10am ET."},
        ],
        "exflings": [
            {"company": "Velo3D", "title": "Manufacturing Engineering Intern",
             "portrait_index": 17},
            {"company": "Carbon", "title": "Materials R&D Intern", "portrait_index": 6},
            {"company": "Locus Robotics", "title": "Robotics Software Intern",
             "portrait_index": 22},
        ],
        "applications": [
            {"company": "Formlabs", "title": "Mechanical Engineering Intern",
             "resume": "hw-v3", "channel": "portal", "portrait_index": 3,
             "req_id": "R-6118842", "portal": "https://boards.greenhouse.io/formlabs",
             "events": [
               {"at": "Aug 02", "stage": "applied", "note": "Sent with the hardware resume."},
               {"at": "Aug 03", "stage": "ack", "note": "Auto-reply, no human yet."},
               {"at": "Aug 09", "stage": "oa", "kind": "take-home",
                "note": "90 min. Mechanism sketch plus a tolerance stack-up."},
               {"at": "Aug 16", "stage": "interview", "kind": "technical",
                "note": "45 min with a design engineer. Went well — asked about FSAE."},
               {"at": "Sep 04", "stage": "onsite", "future": True,
                "note": "10:00, they said 10am ET. Somerville office."}]},
            {"company": "Anduril Industries", "title": "Mechatronics Engineer Intern",
             "resume": "hw-v3", "channel": "referral", "portrait_index": 18,
             "req_id": "R-4712083", "portal": "https://boards.greenhouse.io/andurilindustries",
             "events": [
               {"at": "Aug 14", "stage": "applied",
                "note": "Referral submitted by the FSAE alum."},
               {"at": "Aug 15", "stage": "ack"},
               {"at": "Aug 28", "stage": "recruiter_screen", "future": True,
                "note": "30 min intro call. Prep the ITAR question."}]},
            {"company": "Stripe", "title": "SWE Intern, Infrastructure",
             "resume": "swe-v2", "channel": "portal", "portrait_index": 9,
             "req_id": "R-5901772", "portal": "https://boards.greenhouse.io/stripe",
             "events": [{"at": "Aug 11", "stage": "applied"},
                        {"at": "Aug 11", "stage": "ack",
                         "note": "Nothing since. 10 days of silence."}]},
        ],
        "rejections": [
            {"company": "Waymo", "stage": "resume screen", "rarity": "common",
             "depth": 1, "portrait_index": 4},
            {"company": "Nuro", "stage": "resume screen", "rarity": "common",
             "depth": 1, "portrait_index": 9},
            {"company": "Relativity", "stage": "online assessment", "rarity": "uncommon",
             "depth": 2, "portrait_index": 16},
            {"company": "Astranis", "stage": "technical round", "rarity": "rare",
             "depth": 5, "portrait_index": 21},
            {"company": "Anduril", "stage": "onsite loop", "rarity": "legendary",
             "depth": 8, "portrait_index": 18},
        ],
    }


def load_real_feed(path: str) -> dict:
    """Adapt a built feed.json into the shape the UI script expects."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)

    for card in data.get("deck", []):
        # The UI wants a plain age in days and a couple of display-only fields.
        card.setdefault("fit_pct", None)
        card.setdefault("requirements", [])
        card.setdefault("warmth", None)
        card.setdefault("referral", False)

    data.setdefault("stats", {})
    data.setdefault("last_refresh_at", data.get("generated_at", ""))
    data.setdefault("applications", [])
    data.setdefault("rejections", [])
    data.setdefault("exflings", [])
    data.setdefault("nudges", [])
    return data


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--out", default="proto/prototype.html")
    ap.add_argument("--feed", help="path to a real feed.json (default: demo data)")
    args = ap.parse_args()

    sprites = load_sprites()
    feed = load_real_feed(args.feed) if args.feed and os.path.exists(args.feed) else demo_feed()

    with open(TEMPLATE, encoding="utf-8") as fh:
        html = fh.read()
    html = html.replace("__SPRITES__", json.dumps(sprites))
    html = html.replace("__FEED__", json.dumps(feed))

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(html)

    kb = os.path.getsize(args.out) / 1024
    kind = "real" if args.feed and os.path.exists(args.feed) else "demo"
    print(f"{len(sprites)} sprites · {len(feed['deck'])} {kind} cards · {kb:.0f} KB -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

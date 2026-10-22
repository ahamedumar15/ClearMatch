"""Generate the synthetic demo data set. All people, IDs and notices are fictional.

Writes:
  data/customers.csv          500 customers, 12 of them planted near-matches
  data/answer_key.json        expected decision for every planted near-match
  data/watchlist_seed.json    existing (fictional) watchlist entries
  data/notices/*.txt          FIU notice templates (one clean, one unparseable)

Run: python scripts/make_data.py
"""
import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SEED = 2026

SINHALA_FIRST = ["Nimal", "Kamal", "Sunil", "Chamari", "Dilani", "Tharindu", "Kasun", "Sanduni", "Ruwan",
                 "Anushka", "Dinesh", "Lahiru", "Nadeesha", "Ishara", "Pradeep", "Shanika", "Chathura",
                 "Malsha", "Gayan", "Hasini", "Upul", "Sajith", "Iresha", "Buddhika", "Thilini"]
SINHALA_LAST = ["Perera", "Fernando", "de Silva", "Jayasinghe", "Wickramasinghe", "Bandara", "Gunawardena",
                "Ratnayake", "Herath", "Dissanayake", "Kumara", "Senanayake", "Wijesinghe", "Karunaratne",
                "Weerasinghe", "Abeysekera", "Liyanage", "Rodrigo", "Samarasinghe", "Ekanayake"]
TAMIL_FIRST = ["Suresh", "Priya", "Karthik", "Lakshmi", "Ramesh", "Vani", "Arjun", "Kavitha", "Senthil",
               "Meena", "Gowri", "Prakash"]
TAMIL_LAST = ["Sivakumar", "Rajendran", "Selvarajah", "Nadarajah", "Thambiah", "Krishnan", "Ganeshan",
              "Mahendran"]
MUSLIM_FIRST = ["Mohamed Rizwan", "Fathima", "Ahamed", "Ayesha", "Imran", "Rifka", "Nazeer", "Shifana",
                "Muhammad Faiz", "Zainab"]
MUSLIM_LAST = ["Rauf", "Cassim", "Marikar", "Hameed", "Ismail", "Farook", "Jaleel"]
FOREIGN = [
    ("Oliver Grant", "British"), ("Mei Lin Tan", "Singaporean"), ("Rahul Mehta", "Indian"),
    ("Sofia Rossi", "Italian"), ("Hans Becker", "German"), ("Yuki Tanaka", "Japanese"),
    ("Ahmed Khan", "Pakistani"), ("Elena Petrova", "Bulgarian"), ("Dmitri Sokolov", "Russian"),
    ("Anna Kowalska", "Polish"), ("Liam O'Connor", "Irish"), ("Chen Wei", "Chinese"),
    ("Igor Volkov", "Russian"), ("Natalia Orlova", "Ukrainian"),
]
CITIES = ["Colombo 03", "Colombo 05", "Colombo 07", "Kandy", "Galle", "Jaffna", "Negombo", "Kurunegala",
          "Matara", "Batticaloa", "Trincomalee", "Ratnapura", "Dehiwala", "Moratuwa"]
OCCUPATIONS = ["Teacher", "Engineer", "Shop owner", "Accountant", "Nurse", "Software developer",
               "Civil servant", "Tea estate manager", "Driver", "Doctor", "Retired", "Student",
               "Garment exporter", "Hotel manager", "Fisheries trader"]

# The new designation every demo run receives (fictional person).
DESIGNATION = {
    "reference": "SYN-PF-2026-014",
    "primary_name": "Arkadi Petrovich VOLKANOV",
    "aliases": ["Arkady Volkanov", "Arkadi Volkanoff", "A. P. Volkanov"],
    "dob": "1971-08-22",
    "nationality": "Russian Federation",
    "passport": "N4471932",
}

# (customer_id, name, dob, nationality, passport, city, occupation, expected decision, why)
PLANTED = [
    ("C00037", "Arkadi Volkanov", "1988-04-17", "Russian", "R7720415", "Colombo 03", "Yoga instructor", "CLEAR", "DOB and passport differ"),
    ("C00058", "Arkady P. Volkanov", "1990-11-02", "Russian", "R6619082", "Galle", "Surf school owner", "CLEAR", "DOB and passport differ"),
    ("C00091", "Arkadiy Volkanoff", "1962-01-29", "Ukrainian", "FU349920", "Kandy", "Retired", "CLEAR", "DOB, passport and nationality differ"),
    ("C00124", "A. Volkanov", "1979-06-05", "Belarusian", "MP4410723", "Negombo", "Ship chandler", "CLEAR", "DOB, passport and nationality differ"),
    ("C00166", "Arkadii P. Volkanov", "", "Russian", "", "Colombo 07", "Consultant", "ESCALATE", "Name and nationality match; DOB and ID missing"),
    ("C00203", "Arkadia Volkanova", "1993-09-14", "Russian", "R5502318", "Colombo 05", "Graphic designer", "CLEAR", "DOB and passport differ"),
    ("C00247", "Arcadi Volcanov", "1958-12-03", "Moldovan", "B0091442", "Matara", "Retired", "CLEAR", "DOB, passport and nationality differ"),
    ("C00288", "Arkadi Volkanoff", "1971-08-22", "Russian", "N4471932", "Colombo 07", "Import/export consultant", "RECOMMEND_FREEZE", "DOB, passport and nationality match"),
    ("C00311", "Volkanov Arkadi", "1984-07-21", "Russian", "R8834106", "Colombo 07", "Restaurant owner", "CLEAR", "DOB and passport differ"),
    ("C00359", "Arkady Wolkanow", "1975-03-30", "Polish", "EA2231987", "Kandy", "Gem trader", "CLEAR", "DOB, passport and nationality differ"),
    ("C00402", "Arkadi Volkhanov", "2001-05-09", "Kazakh", "N1129384", "Colombo 02", "Student", "CLEAR", "DOB, passport and nationality differ"),
    ("C00455", "Arkadi Petrov Volkanov", "1971-03-02", "Russian", "R9902517", "Colombo 03", "Diving instructor", "CLEAR", "DOB and passport differ (same birth year)"),
]

SEED_WATCHLIST = [
    {"entry_id": "WL-SEED-001", "primary_name": "Kestrel Marine Holdings FZE", "aliases": ["Kestrel Marine"], "dob": "", "nationality": "", "id_numbers": [], "list_name": "UNSC Consolidated List (synthetic)", "reference": "SYN-PF-2024-002", "added_at": "2024-03-11T09:00:00+00:00"},
    {"entry_id": "WL-SEED-002", "primary_name": "Tomas Varga BRENNIK", "aliases": ["T. V. Brennik"], "dob": "1966-02-14", "nationality": "Hungarian", "id_numbers": ["HB0193344"], "list_name": "UNSC Consolidated List (synthetic)", "reference": "SYN-PF-2024-009", "added_at": "2024-07-02T09:00:00+00:00"},
    {"entry_id": "WL-SEED-003", "primary_name": "Rashid Omar QUENTARI", "aliases": ["Rasheed Quentari"], "dob": "1980-10-01", "nationality": "Unknown", "id_numbers": [], "list_name": "UNSC Consolidated List (synthetic)", "reference": "SYN-TF-2025-004", "added_at": "2025-01-20T09:00:00+00:00"},
    {"entry_id": "WL-SEED-004", "primary_name": "Lindqvist Northern Shipping Ltd", "aliases": [], "dob": "", "nationality": "", "id_numbers": ["IMO 9334120"], "list_name": "UNSC Consolidated List (synthetic)", "reference": "SYN-PF-2025-011", "added_at": "2025-06-15T09:00:00+00:00"},
    {"entry_id": "WL-SEED-005", "primary_name": "Mira Solenne DACOURT", "aliases": ["Mira Dacourt"], "dob": "1974-05-30", "nationality": "French", "id_numbers": ["FR22K8811"], "list_name": "UNSC Consolidated List (synthetic)", "reference": "SYN-PF-2025-017", "added_at": "2025-11-03T09:00:00+00:00"},
]

CLEAN_NOTICE = f"""FINANCIAL INTELLIGENCE UNIT - SRI LANKA
Circular No: FIU/TFS/2026/014   (SYNTHETIC - FOR CODE CRUNCH DEMO ONLY)
Date: 21 October 2026
To: All Licensed Commercial Banks and Licensed Specialised Banks

Subject: Amendment to the UN Security Council Consolidated List - new designation

The UN Security Council Committee added the individual below to its Consolidated List on
20 October 2026. Under the United Nations Regulations No. 1 and No. 2 of 2012, reporting
institutions must screen existing and new customers against this entry, freeze any funds or
assets without delay, and report to the FIU.

Designation reference: {DESIGNATION['reference']}
Name: VOLKANOV, Arkadi Petrovich
Also known as: (a) Arkady Volkanov (b) Arkadi Volkanoff (c) A. P. Volkanov
Date of birth: 22 Aug 1971
Place of birth: Murmansk
Nationality: {DESIGNATION['nationality']}
Passport no: {DESIGNATION['passport']}
Other information: Procurement agent for a proliferation financing network.

Director, Financial Intelligence Unit
"""

GARBLED_NOTICE = """FINANCIAL INTELLIGENCE UNIT - SRI LANKA
Circular No: FIU/TFS/2026/015   (SYNTHETIC - FOR CODE CRUNCH DEMO ONLY)
Date: 21 October 2026

Subject: Amendment to the UN Security Council Consolidated List - new designation

Designation reference: SYN-PF-2026-0##
Name: [ILLEGIBLE - SCAN ERROR] ...ANOV, A...
Also known as: ####### ######
Date of birth: ??/??/19??
Nationality: [page 2 missing]
Passport no: N44#####
"""


def random_dob(rng: random.Random) -> str:
    start = date(1945, 1, 1)
    return (start + timedelta(days=rng.randint(0, 365 * 60))).isoformat()


def sri_lankan_nic(rng: random.Random, dob: str) -> str:
    return f"{dob[:4]}{rng.randint(1, 366):03d}{rng.randint(0, 99999):05d}"[:12].ljust(12, "0")


def main() -> None:
    rng = random.Random(SEED)
    DATA.mkdir(exist_ok=True)
    (DATA / "notices").mkdir(exist_ok=True)
    (DATA / "inbox").mkdir(exist_ok=True)

    planted = {p[0]: p for p in PLANTED}
    rows = []
    for n in range(1, 501):
        cid = f"C{n:05d}"
        opened = (date(2012, 1, 1) + timedelta(days=rng.randint(0, 365 * 14))).isoformat()
        tier = rng.choices(["Low", "Medium", "High"], weights=[70, 25, 5])[0]
        if cid in planted:
            _, name, dob, nat, passport, city, occ, *_ = planted[cid]
            rows.append({"customer_id": cid, "full_name": name, "dob": dob, "nationality": nat, "nic": "",
                         "passport_no": passport, "address": city, "occupation": occ, "account_opened": opened,
                         "risk_tier": "Medium", "account_status": "Active"})
            continue
        roll = rng.random()
        dob = random_dob(rng)
        if roll < 0.06:
            name, nat = rng.choice(FOREIGN)
            nic, passport = "", f"{rng.choice('ABEKNPRX')}{rng.randint(1000000, 9999999)}"
        else:
            group = rng.choices(["sinhala", "tamil", "muslim"], weights=[70, 18, 12])[0]
            first, last = {
                "sinhala": (SINHALA_FIRST, SINHALA_LAST),
                "tamil": (TAMIL_FIRST, TAMIL_LAST),
                "muslim": (MUSLIM_FIRST, MUSLIM_LAST),
            }[group]
            name, nat = f"{rng.choice(first)} {rng.choice(last)}", "Sri Lankan"
            nic = sri_lankan_nic(rng, dob)
            passport = f"N{rng.randint(1000000, 9999999)}" if rng.random() < 0.3 else ""
        rows.append({"customer_id": cid, "full_name": name, "dob": dob, "nationality": nat, "nic": nic,
                     "passport_no": passport, "address": rng.choice(CITIES), "occupation": rng.choice(OCCUPATIONS),
                     "account_opened": opened, "risk_tier": tier, "account_status": "Active"})

    with open(DATA / "customers.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    answer_key = {
        "designation_reference": DESIGNATION["reference"],
        "notice": "fiu_2026_014_volkanov.txt",
        "expected_alerts": {p[0]: {"name": p[1], "decision": p[7], "why": p[8]} for p in PLANTED},
        "true_matches": [p[0] for p in PLANTED if p[7] == "RECOMMEND_FREEZE"],
    }
    (DATA / "answer_key.json").write_text(json.dumps(answer_key, indent=2), encoding="utf-8")
    (DATA / "watchlist_seed.json").write_text(json.dumps(SEED_WATCHLIST, indent=2), encoding="utf-8")
    (DATA / "notices" / "fiu_2026_014_volkanov.txt").write_text(CLEAN_NOTICE, encoding="utf-8")
    (DATA / "notices" / "fiu_2026_015_unreadable.txt").write_text(GARBLED_NOTICE, encoding="utf-8")
    print(f"Wrote {len(rows)} customers, {len(PLANTED)} planted near-matches, 2 notices.")


if __name__ == "__main__":
    main()

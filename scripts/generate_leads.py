"""Generate synthetic leads (fake people, fake numbers, example.com emails) -> data/synthetic_leads.csv"""
import csv
import random
from pathlib import Path

random.seed(42)
FIRST = ["Aarav", "Vivaan", "Aditya", "Ishaan", "Rahul", "Karan", "Siddharth", "Manish", "Deepak", "Vikram",
         "Priya", "Sneha", "Ananya", "Divya", "Kavita", "Meera", "Pooja", "Ritu", "Shreya", "Nisha",
         "Arjun", "Farhan", "Gurpreet", "Harish", "Lakshmi", "Mohammed", "Sunita", "Tanvi", "Yash", "Zoya"]
LAST = ["Sharma", "Verma", "Patel", "Reddy", "Nair", "Iyer", "Khan", "Singh", "Gupta", "Joshi", "Das", "Menon",
        "Kulkarni", "Chopra", "Bose", "Pillai", "Agarwal", "Mishra", "Rao", "Kaur"]
CITIES = ["Mumbai", "Delhi", "Bengaluru", "Pune", "Hyderabad", "Chennai", "Kolkata", "Ahmedabad", "Jaipur",
          "Lucknow", "Indore", "Kochi", "Nagpur", "Chandigarh", "Bhopal"]
PURPOSES = ["wedding", "medical emergency", "home renovation", "travel", "debt consolidation", "education",
            "buying a car", "business expansion", ""]
SOURCES = ["website", "google_ads", "partner_app", "referral", "campaign"]
CHANNELS = ["whatsapp", "whatsapp", "whatsapp", "sms", "email", "call"]


def main(n: int = 30):
    rows = []
    names = set()
    while len(rows) < n:
        name = f"{random.choice(FIRST)} {random.choice(LAST)}"
        if name in names:
            continue
        names.add(name)
        employment = random.choice(["salaried"] * 3 + ["self_employed"])
        income = random.choice([18000, 28000, 35000, 45000, 55000, 70000, 90000, 120000, 180000, 250000])
        amount = random.choice([100000, 200000, 300000, 500000, 800000, 1000000, 1500000, 3000000])
        # Lead forms are often incomplete: leave some fields blank on purpose.
        rows.append({
            "name": name,
            "phone": f"+91 90000{len(rows):05d}",
            "email": f"{name.lower().replace(' ', '.')}@example.com",
            "city": random.choice(CITIES),
            "age": random.choice([23, 26, 29, 31, 34, 38, 42, 47, 53, 58, ""]),
            "employment_type": random.choice([employment, employment, ""]),
            "monthly_income": random.choice([income, income, ""]),
            "loan_amount": random.choice([amount, amount, amount, ""]),
            "loan_purpose": random.choice(PURPOSES),
            "source": random.choice(SOURCES),
            "preferred_channel": random.choice(CHANNELS),
            "language": random.choice(["english", "english", "hindi", "hinglish"]),
            "consent": "false" if len(rows) == 7 else "true",  # one lead without contact consent
        })
    out = Path(__file__).resolve().parent.parent / "data" / "synthetic_leads.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"wrote {len(rows)} leads to {out}")


if __name__ == "__main__":
    main()

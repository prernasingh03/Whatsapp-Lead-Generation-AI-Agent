"""Find local businesses (free, OpenStreetMap) and import leads from CSV."""
import csv
import io

import requests

from . import db
from .config import Config

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS = "https://overpass-api.de/api/interpreter"

# Friendly category -> OpenStreetMap tag
CATEGORIES = {
    "restaurant": ("amenity", "restaurant"),
    "cafe": ("amenity", "cafe"),
    "dentist": ("amenity", "dentist"),
    "clinic": ("amenity", "clinic"),
    "pharmacy": ("amenity", "pharmacy"),
    "gym": ("leisure", "fitness_centre"),
    "salon": ("shop", "hairdresser"),
    "beauty": ("shop", "beauty"),
    "real_estate": ("office", "estate_agent"),
    "bakery": ("shop", "bakery"),
    "clothes": ("shop", "clothes"),
    "electronics": ("shop", "electronics"),
    "hotel": ("tourism", "hotel"),
    "school": ("amenity", "school"),
}


def find_businesses(category, city, limit=50):
    """Return a list of lead dicts from OpenStreetMap. Only businesses with a name."""
    if category not in CATEGORIES:
        raise ValueError(f"Unknown category. Choose one of: {', '.join(CATEGORIES)}")
    headers = {"User-Agent": Config.OSM_USER_AGENT}
    geo = requests.get(NOMINATIM, params={"q": city, "format": "json", "limit": 1}, headers=headers, timeout=30)
    geo.raise_for_status()
    hits = geo.json()
    if not hits:
        raise ValueError(f"City not found: {city}")
    south, north, west, east = hits[0]["boundingbox"]
    key, val = CATEGORIES[category]
    query = f"""
    [out:json][timeout:60];
    nwr["{key}"="{val}"]["name"]({south},{west},{north},{east});
    out center tags {int(limit)};
    """
    r = requests.post(OVERPASS, data={"data": query}, headers=headers, timeout=90)
    r.raise_for_status()
    leads = []
    for el in r.json().get("elements", []):
        t = el.get("tags", {})
        addr = ", ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street"), t.get("addr:suburb")) if x)
        leads.append(
            {
                "name": t.get("name"),
                "category": category,
                "address": addr or None,
                "city": t.get("addr:city") or city,
                "phone": t.get("phone") or t.get("contact:phone") or t.get("contact:whatsapp"),
                "email": t.get("email") or t.get("contact:email"),
                "website": t.get("website") or t.get("contact:website"),
                "source": "openstreetmap",
            }
        )
    return leads


CSV_ALIASES = {
    "business_name": "name", "business": "name", "company": "name",
    "mobile": "phone", "whatsapp": "phone", "phone_number": "phone", "contact": "phone",
    "type": "category", "industry": "category",
    "url": "website", "site": "website",
    "location": "city",
}


def parse_csv(text):
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for raw in reader:
        row = {}
        for k, v in raw.items():
            if k is None:
                continue
            key = k.strip().lower().replace(" ", "_")
            key = CSV_ALIASES.get(key, key)
            row[key] = (v or "").strip()
        if row.get("opted_in"):
            row["opted_in"] = row["opted_in"].lower() in ("1", "yes", "true", "y")
        if row.get("rating"):
            try:
                row["rating"] = float(row["rating"])
            except ValueError:
                row["rating"] = None
        rows.append(row)
    return rows


def import_leads(conn, rows, source=None):
    """Save leads, merging duplicates. Returns a summary dict."""
    summary = {"added": 0, "duplicates": 0, "skipped": 0, "duplicate_details": []}
    for row in rows:
        if source and not row.get("source"):
            row["source"] = source
        if not row.get("name"):
            summary["skipped"] += 1
            continue
        lead_id, created, why = db.upsert_lead(conn, row)
        if created:
            summary["added"] += 1
        else:
            summary["duplicates"] += 1
            summary["duplicate_details"].append({"name": row["name"], "matched_lead": lead_id, "reason": why})
    return summary

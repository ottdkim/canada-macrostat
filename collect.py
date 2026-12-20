"""
Dae's MacroStat - daily data collector

Fetches Canadian macro series from the Bank of Canada (Valet API) and
Statistics Canada (WDS API), computes derived indicators, validates them,
adds upcoming release dates, and writes data.json for the dashboard.

Run:  python collect.py
"""
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

ROOT = Path(__file__).parent
DATA_FILE = ROOT / "data.json"
CALENDAR_FILE = ROOT / "calendar.json"
TZ = ZoneInfo("America/Toronto")

BASE = "https://www.bankofcanada.ca/valet"
WDS = "https://www150.statcan.gc.ca/t1/wds/rest"


# =============================================================================
# 1. Settings
# =============================================================================

# ---- Bank of Canada (Valet) ----
BOC_SERIES = {
    "policy_rate": "V39079",            # Policy rate (overnight target)
    "corra":       "AVG.INTWO",         # CORRA
    "prime_rate":  "V80691311",         # Commercial bank prime rate
    "gov_2y":      "BD.CDN.2YR.DQ.YLD", # 2-year government bond yield
    "gov_5y":      "BD.CDN.5YR.DQ.YLD", # 5-year government bond yield
    "gov_10y":     "BD.CDN.10YR.DQ.YLD",# 10-year government bond yield
    "cpi_trim":    "CPI_TRIM",          # Core CPI (trim)
    "cpi_median":  "CPI_MEDIAN",        # Core CPI (median)
    "usdcad":      "FXUSDCAD",          # USD/CAD exchange rate
    "bcpi":        "M.BCPI",            # BoC commodity price index (monthly)
}
BOC_META = {
    "policy_rate":   ("Policy rate",               "%",          "event"),
    "corra":         ("CORRA",                     "%",          "daily"),
    "prime_rate":    ("Prime rate",                "%",          "monthly"),
    "gov_2y":        ("2-year GoC yield",          "%",          "daily"),
    "gov_5y":        ("5-year GoC yield",          "%",          "daily"),
    "gov_10y":       ("10-year GoC yield",         "%",          "daily"),
    "spread_10y_2y": ("10y − 2y spread",           "pp",         "daily"),
    "cpi_trim":      ("CPI-trim",                  "% y/y",      "monthly"),
    "cpi_median":    ("CPI-median",                "% y/y",      "monthly"),
    "usdcad":        ("USD/CAD",                   "C$ per US$", "daily"),
    "bcpi":          ("BoC commodity price index", "index",      "monthly"),
    }
DAILY = {"corra", "gov_2y", "gov_5y", "gov_10y", "spread_10y_2y", "usdcad"}
DECIMALS = {"usdcad": 4, "bcpi": 1}

# ---- Statistics Canada (WDS) ----

SC_VECTORS = {
    "cpi_index":      (41690973, 90),
    "unemployment":   (2062815,  78),
    "employment":     (2062811,  78),
    "gdp_monthly":    (65201210, 78),
    "wages":          (2132579,  90),
    "real_gdp_q":     (62305752, 28),
    "nominal_gdp_q":  (62305783, 28),
    "retail":         (1446859483, 78),
    "housing_starts": (52300157, 78),
}
SC_META = {
    "cpi_yoy":          ("CPI inflation",          "% y/y",       "monthly",   1),
    "unemployment":     ("Unemployment rate",      "%",           "monthly",   1),
    "employment_mom":   ("Employment change",      "k jobs",      "monthly",   1),
    "wage_yoy":         ("Avg hourly wage growth", "% y/y",       "monthly",   1),
    "real_gdp_qoq_ar":  ("Real GDP growth",        "% q/q ann.",  "quarterly", 1),
    "nominal_gdp":      ("Nominal GDP",            "C$ tn ann.",  "quarterly", 2),
    "real_gdp_mom":     ("Monthly real GDP",       "% m/m",       "monthly",   1),
    "retail_sales_mom": ("Retail sales",           "% m/m",       "monthly",   1),
    "housing_starts":   ("Housing starts",         "k units SAAR","monthly",   0),
}

# ---- Which official release updates each series (keys in calendar.json) ----
RELEASE_OF = {
    "cpi_yoy": "cpi", "cpi_trim": "cpi", "cpi_median": "cpi",
    "unemployment": "lfs", "employment_mom": "lfs", "wage_yoy": "lfs",
    "real_gdp_mom": "gdp_monthly",
    "real_gdp_qoq_ar": "gdp_quarterly", "nominal_gdp": "gdp_quarterly",
    "retail_sales_mom": "retail",
}

# ---- Validation: plausible range for the latest value ----
VALID_RANGE = {
    "policy_rate": (0, 10), "corra": (0, 10), "prime_rate": (1, 15),
    "gov_2y": (-1, 10), "gov_5y": (-1, 10), "gov_10y": (-1, 10), "spread_10y_2y": (-3, 3),
    "cpi_trim": (-2, 10), "cpi_median": (-2, 10), "usdcad": (1.0, 1.8), "bcpi": (200, 1500),
    "cpi_yoy": (-3, 12), "unemployment": (2, 20), "employment_mom": (-500, 500),
    "wage_yoy": (-5, 15), "real_gdp_qoq_ar": (-40, 40), "nominal_gdp": (1, 6),
    "real_gdp_mom": (-15, 15), "retail_sales_mom": (-20, 20), "housing_starts": (100, 500),
}
# ---- Validation: how old the latest point may be before we call it stale ----
MAX_AGE_DAYS = {"daily": 10, "event": 45, "monthly": 130, "quarterly": 250}


# =============================================================================
# 2. Fetch
# =============================================================================

# TODO 3: 01 노트북의 get_valet() 함수를 그대로 붙여넣으세요.
def get_valet(code, start_date="2019-01-01"):
    url = f"{BASE}/observations/{code}/json"
    r = requests.get(url, params={"start_date": start_date}, timeout=30)
    r.raise_for_status()
    obs = r.json()["observations"]

    s = pd.Series(
        {o["d"]: o.get(code, {}).get("v") for o in obs},
        name=code,
    )
    s.index = pd.to_datetime(s.index)
    s = pd.to_numeric(s, errors="coerce").dropna().sort_index()
    return s



def get_statcan(vectors):
    body = [{"vectorId": v, "latestN": n} for v, n in vectors.values()]
    r = requests.post(f"{WDS}/getDataFromVectorsAndLatestNPeriods", json=body, timeout=60)
    r.raise_for_status()

    id_to_key = {v: k for k, (v, n) in vectors.items()}
    
    out = {}
    for item in r.json():
        if item.get("status") != "SUCCESS":
            print("FAILED:", item)
            continue
        obj = item["object"]
        key = id_to_key[obj["vectorId"]]
        pts = obj["vectorDataPoint"]
        s = pd.Series({p["refPer"]: p["value"] for p in pts}, name=key)
        s.index = pd.to_datetime(s.index)
        out[key] = pd.to_numeric(s, errors="coerce").dropna().sort_index()
    return out


# =============================================================================
# 3. Transform
# =============================================================================

def to_monthly(s):
    return s.resample("MS").last().dropna()


def entry(label, unit, freq, source, s, nd):
    return {
        "label": label, "unit": unit, "freq": freq, "source": source,
        "data": [[d.strftime("%Y-%m-%d"), round(float(v), nd)] for d, v in s.items()],
    }


def build_boc():
    raw = {}
    for key, code in BOC_SERIES.items():
        try:
            raw[key] = get_valet(code)
        except Exception as e:
            print(f"  [WARN] BoC {key} ({code}) failed: {e}")
    if "gov_10y" in raw and "gov_2y" in raw:
        raw["spread_10y_2y"] = (raw["gov_10y"] - raw["gov_2y"]).dropna()

    out = {}
    for key, s in raw.items():
        label, unit, freq = BOC_META[key]
        data = s if key in DAILY else to_monthly(s)
        source = "Bank of Canada" + (" (computed)" if key == "spread_10y_2y" else "")
        out[key] = entry(label, unit, freq, source, data, DECIMALS.get(key, 2))
    return out


def build_statcan():
    sc = get_statcan(SC_VECTORS)
    calc = {}

        # Headline CPI: Year-over-year (YoY) % change (unadjusted)
    if "cpi_index" in sc:
        c = sc["cpi_index"]
        calc["cpi_yoy"] = ((c / c.shift(12) - 1) * 100).dropna()

        # Unemployment rate: Level in % (seasonally adjusted, used as-is)
    if "unemployment" in sc:
        calc["unemployment"] = sc["unemployment"]

        # Quarterly real GDP: Quarter-over-quarter (QoQ) annualized % change (chained 2017 CAD, SAAR)
    if "real_gdp_q" in sc:
        g = sc["real_gdp_q"]
        calc["real_gdp_qoq_ar"] = (((g / g.shift(1)) ** 4 - 1) * 100).dropna()

        # Monthly real GDP (all industries): Month-over-month (MoM) % change (basic prices, SAAR)
    if "gdp_monthly" in sc:
        calc["real_gdp_mom"] = (sc["gdp_monthly"].pct_change() * 100).dropna()

        # Average hourly wages (LFS): Year-over-year (YoY) % change (unadjusted)
    if "wages" in sc:
        w = sc["wages"]
        calc["wage_yoy"] = ((w / w.shift(12) - 1) * 100).dropna()

        # Employment: Month-over-month (MoM) net change in thousands of persons (not %, seasonally adjusted)
    if "employment" in sc:
        calc["employment_mom"] = sc["employment"].diff().dropna()

        # Retail sales: Month-over-month (MoM) % change (seasonally adjusted)
    if "retail" in sc:
        calc["retail_sales_mom"] = (sc["retail"].pct_change() * 100).dropna()

    if "nominal_gdp_q" in sc:
        calc["nominal_gdp"] = sc["nominal_gdp_q"] / 1_000_000
        
    if "housing_starts" in sc:
        calc["housing_starts"] = sc["housing_starts"]

    out = {}
    for key, s in calc.items():
        label, unit, freq, nd = SC_META[key]
        source = "CMHC via Statistics Canada" if key == "housing_starts" else "Statistics Canada"
        out[key] = entry(label, unit, freq, source, s, nd)
    return out


# =============================================================================
# 4. Validate
# =============================================================================

def check(key, item, today):
    """Return None if the series looks right, else a short reason."""
    if not item["data"]:
        return "no data"
    last_date, last_value = item["data"][-1]
    lo, hi = VALID_RANGE.get(key, (float("-inf"), float("inf")))
    if not lo <= last_value <= hi:
        return f"latest value {last_value} outside {lo}..{hi}"
    age = (today - date.fromisoformat(last_date)).days
    max_age = MAX_AGE_DAYS.get(item["freq"], 400)
    if age > max_age:
        return f"latest point {last_date} is {age} days old (limit {max_age}) - series may be discontinued"
    return None


# =============================================================================
# 5. Calendar
# =============================================================================

def next_date(dates, today):
    """First date strictly after today (releases happen at 8:30 ET, before this job runs)."""
    upcoming = [d for d in dates if date.fromisoformat(d) > today]
    return min(upcoming) if upcoming else None


def load_calendar():
    if CALENDAR_FILE.exists():
        return json.loads(CALENDAR_FILE.read_text(encoding="utf-8"))
    print("  [WARN] calendar.json not found - no release dates")
    return {"boc_decisions": [], "releases": {}}


# =============================================================================
# 6. Main
# =============================================================================

def main():
    today = datetime.now(TZ).date()
    print(f"Dae's MacroStat collector - {today}")

    # Previous file: used as a fallback for any series that fails today
    old = {}
    if DATA_FILE.exists():
        old = json.loads(DATA_FILE.read_text(encoding="utf-8")).get("series", {})

    fresh = {}
    for name, build in [("Bank of Canada", build_boc), ("Statistics Canada", build_statcan)]:
        try:
            part = build()
            fresh.update(part)
            print(f"  OK   {name}: {len(part)} series")
        except Exception as e:
            print(f"  [WARN] {name} failed entirely: {e}")

    # Validate: keep good fresh series, fall back to yesterday's copy for the rest
    series, fallback = {}, []
    for key in sorted(set(fresh) | set(old)):
        problem = check(key, fresh[key], today) if key in fresh else "not fetched"
        if problem is None:
            series[key] = fresh[key]
        else:
            print(f"  [WARN] {key}: {problem}")
            if key in old:
                series[key] = old[key]
                fallback.append(key)

    if not any(k in fresh and k not in fallback for k in series):
        print("ERROR: no fresh data at all - data.json left unchanged")
        sys.exit(1)

    # Upcoming release dates
    cal = load_calendar()
    for key, item in series.items():
        rel = RELEASE_OF.get(key)
        nd = next_date(cal["releases"].get(rel, []), today) if rel else None
        item.pop("next_release", None)
        if nd:
            item["next_release"] = nd

    data = {
        "meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sample": False,
            "fallback": fallback,
        },
        "events": {"next_boc_decision": next_date(cal["boc_decisions"], today)},
        "series": series,
    }
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Saved {len(series)} series to {DATA_FILE.name}"
          + (f" ({len(fallback)} from previous run: {', '.join(fallback)})" if fallback else ""))


if __name__ == "__main__":
    main()

import time
import re
from typing import List, Tuple, Dict, Any
import math

import requests
import pandas as pd
import streamlit as st
from xml.sax.saxutils import escape as _xml_escape

from io import BytesIO
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, ListFlowable, ListItem
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.units import inch

# --- Persistent app state ---
if "has_run" not in st.session_state:
    st.session_state.has_run = False
    st.session_state.df = None          # full filtered trials dataframe
    st.session_state.short = None       # shortlisted trials for the report
    st.session_state.papers = None      # top-5 papers
    st.session_state.keywords = []      # extracted keywords from profile
    st.session_state.profile = {        # parsed patient profile bits
        "age": None, "sex": "", "city": "", "country": ""
    }

CTGOV_V2_BASE = "https://clinicaltrials.gov/api/v2/studies"
# Fixed ALS query (no UI input)
DEFAULT_QUERY = '(ALS OR "amyotrophic lateral sclerosis" OR "motor neuron disease" OR "Lou Gehrig")'

# ---------------- Utilities ----------------
def _is_num(x) -> bool:
    return isinstance(x, (int, float)) and not math.isnan(x)

def _clean_text(x: Any) -> str:
    if x is None:
        return ""
    if isinstance(x, (list, tuple)):
        x = "; ".join([str(i) for i in x if i])
    x = str(x)
    return re.sub(r"\s+", " ", x).strip()

def _as_dict(maybe_dict):
    return maybe_dict if isinstance(maybe_dict, dict) else {}

def _as_list(maybe_list):
    return maybe_list if isinstance(maybe_list, list) else []

def _parse_age_to_years(s: str) -> float | None:
    if not s or not isinstance(s, str):
        return None
    s = s.strip().lower()
    if s in ("n/a", "na", "not applicable"):
        return None
    m = re.match(r"^\s*(\d+)\s*(year|years|month|months|day|days)\s*$", s)
    if not m:
        return None
    val = int(m.group(1))
    unit = m.group(2)
    if "year" in unit: return float(val)
    if "month" in unit: return float(val) / 12.0
    if "day" in unit: return float(val) / 365.0
    return None

# --- Simple profile parser (regex-based; no heavy deps) ---
_STOPWORDS = {
    "the","and","for","with","to","of","a","an","my","our","in","from","on","at","we",
    "is","are","be","have","has","had","as","by","about","this","that","it","i","he",
    "she","they","them","his","her","their","patient","years","year","old","y/o","yo",
    "male","female","man","woman","age","live","lives","living","located","diagnosed",
    "since","using","use","need","looking","lookingfor","seeking","help","support"
}
_KNOWN_TERMS = {
    # --- Approved / Experimental Treatments ---
    "riluzole", "rilutek", "tiglutik", "exservan",
    "edaravone", "radicava", "radicava ors",
    "tofersen", "qalsody", "masitinib", "arimoclomol",
    "sodium phenylbutyrate", "taurursodiol", "rencofilstat", "trehalose",
    "high dose methylcobalamin", "methylcobalamin",
    "stem cell", "stem-cell therapy", "gene therapy", "antisense oligonucleotide",
    "oligonucleotide", "AAV", "viral vector", "CRISPR", "SOD1", "C9orf72", "TDP43", "FUS",
    "AMX0035", "Albrioza", "NurOwn", "Neurotrophin", "Regenexbio", "Clene", "CNM-Au8",

    # --- Genetic / Molecular Terms ---
    "genetic", "mutation", "variant", "familial", "sporadic",
    "genotype", "phenotype", "biomarker", "mRNA", "RNA", "DNA",
    "neurofilament", "NF-L", "neuroinflammation", "oxidative stress",
    "protein aggregation", "misfolded protein",

    # --- Symptoms / Disease Progression ---
    "respiratory", "breathing", "ventilation", "tracheostomy", "dyspnea",
    "muscle weakness", "spasticity", "atrophy", "cramps",
    "speech", "dysarthria", "voice", "communication",
    "swallow", "dysphagia", "nutrition", "PEG", "feeding tube",
    "limb onset", "bulbar onset", "upper motor neuron", "lower motor neuron",
    "mobility", "fatigue", "tremor", "spasms", "pain",

    # --- Assistive / Adaptive Devices ---
    "wheelchair", "walker", "mobility aid", "assistive device", "eye tracking",
    "eye gaze", "speech device", "communication device", "AAC", "ventilator",
    "noninvasive ventilation", "BiPAP", "cough assist", "feeding tube", "PEG tube",

    # --- Clinical / Diagnostic Terms ---
    "ALSFRS", "ALSFRS-R", "functional rating", "forced vital capacity", "FVC",
    "pulmonary", "spirometry", "MRI", "electromyography", "EMG",
    "nerve conduction", "biopsy", "cerebrospinal fluid", "CSF",
    "neurodegeneration", "neuroprotection", "axon", "motor neuron",
    "brainstem", "spinal cord", "bulbar",

    # --- Research / Trial Design ---
    "placebo", "randomized", "double blind", "open label", "phase 1", "phase 2", "phase 3",
    "dose escalation", "safety", "efficacy", "tolerability", "biomarker endpoint",
    "extension study", "longitudinal", "observational", "natural history",
    "registry", "expanded access", "compassionate use",

    # --- Supportive / Quality of Life ---
    "caregiver", "nutrition", "physiotherapy", "speech therapy",
    "occupational therapy", "rehabilitation", "assistive technology",
    "home care", "palliative care", "multidisciplinary clinic",
    "mobility support", "communication aid", "mental health", "anxiety", "depression",
    "sleep", "quality of life", "fatigue management",

    # --- Clinical Centers / Biomarker Initiatives ---
    "NEALS", "PRO-ACT", "ALSSmartCare", "Answer ALS", "CReATe Consortium",
    "Target ALS", "ALSpire", "NIH", "Biogen", "Ionis", "Clene", "Regenexbio", "Amylyx"
}

def parse_patient_profile_free_text(text: str) -> tuple[int | None, str, str, str, List[str]]:
    """
    Returns (age, sex('MALE'/'FEMALE'/''), city, country, keywords[])
    Heuristics:
      - age: 'age 55', '55 years', '55yo', '55 y/o'
      - sex: male/female/man/woman/m/f
      - location: phrases 'in X, Y' or 'from X, Y' (first two tokens as city, country)
      - keywords: remaining content minus stopwords (len>=4) + known ALS terms
    """
    if not text:
        return None, "", "", "", []

    t = " " + text.strip() + " "

    # age
    age = None
    m = re.search(r"(?:age\s*:?\s*)?(\d{1,3})\s*(?:years?|yrs?|y/o|yo)?", t, flags=re.I)
    if m:
        try:
            age = int(m.group(1))
            if age > 120: age = None
        except Exception:
            age = None

    # sex
    sex = ""
    if re.search(r"\b(male|man|\bm\b)\b", t, flags=re.I):
        sex = "MALE"
    if re.search(r"\b(female|woman|\bf\b)\b", t, flags=re.I):
        sex = "FEMALE"

    # location
    city, country = "", ""
    mloc = re.search(r"\b(?:in|from)\s+([A-Za-z \-'.]+?)(?:,|\.)\s*([A-Za-z \-'.]+)", t, flags=re.I)
    if mloc:
        city = mloc.group(1).strip().title()
        country = mloc.group(2).strip().title()
    else:
        c1 = re.search(r"city\s*=\s*([A-Za-z \-'.]+)", t, flags=re.I)
        c2 = re.search(r"country\s*=\s*([A-Za-z \-'.]+)", t, flags=re.I)
        if c1: city = c1.group(1).strip().title()
        if c2: country = c2.group(1).strip().title()

    # keywords
    tokens = [w.lower() for w in re.findall(r"[a-zA-Z][a-zA-Z\-]{2,}", t)]
    keywords = []
    seen = set()
    for w in tokens:
        if w in _STOPWORDS: continue
        if len(w) < 4 and w not in {"als","ftd"}: continue
        if w not in seen:
            seen.add(w)
            keywords.append(w)
    # add known terms if present
    for k in _KNOWN_TERMS:
        if re.search(rf"\b{k}\b", t, flags=re.I) and k not in keywords:
            keywords.append(k)

    return age, sex, city, country, keywords[:15]  # keep it tight

def _profile_summary_lines(age, sex, patient_city, patient_country, keywords):
    parts = []
    if age is not None: parts.append(f"Age: {age}")
    if sex: parts.append(f"Sex: {sex}")
    if patient_city or patient_country:
        where = ", ".join([w for w in [patient_city, patient_country] if w])
        parts.append(f"Location: {where}")
    if keywords:
        parts.append("Keywords: " + ", ".join(sorted(set(keywords))))
    return " • ".join(parts) if parts else "Not provided"

def _trial_bullets_for_pdf(short_df: pd.DataFrame) -> list[str]:
    lines = []
    for _, r in short_df.iterrows():
        where = r.get("city") or r.get("country") or "Location TBD"
        miny = r.get("min_age_years"); maxy = r.get("max_age_years"); std = r.get("std_ages") or []
        elig_bits = []
        if _is_num(miny): elig_bits.append(f"min age {int(miny)}y")
        if _is_num(maxy): elig_bits.append(f"max age {int(maxy)}y")
        if std: elig_bits.append("age groups: " + ", ".join(s.title() for s in std))
        sa = (r.get("sex_allowed") or "").upper()
        if sa and sa != "ALL": elig_bits.append(f"sex allowed: {sa}")
        elig_str = (" | ".join(elig_bits)) if elig_bits else "—"

        line = (
            f"{r['title']} "
            f"(NCT: {r['trial_id']})\n"
            f"Status: {r['status']} • Phase: {r.get('phase') or 'N/A'} • Type: {r.get('study_type') or 'N/A'}\n"
            f"Sites: {where} • Last update: {r.get('last_update') or 'N/A'} • fit_score: {r.get('fit_score',0):.3f}\n"
            f"Eligibility: {elig_str}"
        )
        lines.append(line)
    return lines

def _paper_bullets_for_pdf(papers_df: pd.DataFrame) -> list[str]:
    lines = []
    for _, p in papers_df.iterrows():
        year = f" ({p['year']})" if p.get("year") else ""
        line = f"{p['citation']}{year} — Related trial: {p['trial_id']}"
        lines.append(line)
    return lines

def build_pdf_report(
    short_df: pd.DataFrame,
    papers_df: pd.DataFrame,
    age, sex, patient_city, patient_country,
    keywords
) -> bytes:
    """Return PDF bytes for the Caregiver Intelligence Report (no table)."""
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=LETTER,
        leftMargin=0.7*inch, rightMargin=0.7*inch,
        topMargin=0.7*inch, bottomMargin=0.7*inch
    )
    styles = getSampleStyleSheet()
    H1 = styles["Heading1"]; H2 = styles["Heading2"]; P = styles["BodyText"]

    # ----- small helpers (same logic as UI) -----
    def _hits_for_pdf(r, kws):
        hay = " ".join([
            r.get("title",""), r.get("summary",""), r.get("criteria",""),
            r.get("intervention",""), r.get("primary_outcome","")
        ]).lower()
        uniq = {k.lower() for k in (kws or []) if k}
        return sum(1 for k in uniq if re.search(rf"\b{re.escape(k)}\b", hay))

    def _eligibility_bits_for_pdf(r):
        bits = []
        miny = r.get("min_age_years")
        maxy = r.get("max_age_years")
        std  = r.get("std_ages") or []
        if _is_num(miny): bits.append(f"min age {int(miny)}y")
        if _is_num(maxy): bits.append(f"max age {int(maxy)}y")
        if std: bits.append("age groups: " + ", ".join(s.title() for s in std))
        sa = (r.get("sex_allowed") or "").upper()
        if sa and sa != "ALL": bits.append(f"sex allowed: {sa}")
        return bits

    # ----- build story -----
    story = []
    story.append(Paragraph("ALS / MND – Caregiver Intelligence Report", H1))
    story.append(Spacer(1, 0.15*inch))

    # profile
    story.append(Paragraph("<b>Patient Profile</b>", H2))
    story.append(Paragraph(_profile_summary_lines(age, sex, patient_city, patient_country, keywords), P))
    story.append(Spacer(1, 0.1*inch))
    story.append(Paragraph(
        "What is <i>fit_score</i>? A simple 0–1 score that blends eligibility (age/sex rules in the trial) "
        "and keyword relevance (your terms appearing in the trial’s title/summary/criteria/interventions/outcomes). "
        "Weight is 50/50; it helps sort options and is not medical advice.", P))
    story.append(Spacer(1, 0.2*inch))

    # trials (mirrors UI content + links)
    story.append(Paragraph("Recommended Trials", H2))
    bullets = []
    for _, r in (short_df if short_df is not None else pd.DataFrame()).iterrows():
        nct   = _xml_escape(str(r["trial_id"]))
        title = _xml_escape(str(r["title"]))
        link  = f"https://clinicaltrials.gov/study/{nct}"
        where = r.get("city") or r.get("country") or "Location TBD"

        hitn = _hits_for_pdf(r, keywords)
        why_parts = []
        if hitn:
            why_parts.append(f"matched <b>{hitn}</b> of your keywords")
        elig = _eligibility_bits_for_pdf(r)
        if elig:
            why_parts.append("eligibility: " + ", ".join(elig))
        why_line = "; ".join(why_parts) if why_parts else "profile/keyword relevance"

        line = (
            f"<b><a href='{link}' color='blue'>{title}</a></b><br/>"
            f"Status: {r['status']} • Phase: {r.get('phase') or 'N/A'} • "
            f"Type: {r.get('study_type') or 'N/A'}<br/>"
            f"Sites: {where} • Last update: {r.get('last_update') or 'N/A'} • "
            f"fit_score: {r.get('fit_score', 0):.3f}<br/>"
            f"<i>Why this might fit:</i> {why_line}"
        )
        bullets.append(ListItem(Paragraph(line, P), leftIndent=0))

    if bullets:
        story.append(ListFlowable(bullets, bulletType="bullet"))
    else:
        story.append(Paragraph("No trials matched the current filters.", P))
    story.append(Spacer(1, 0.2*inch))

    # papers (clickable PubMed + clickable NCT)
    story.append(Paragraph("Recent Papers Likely Relevant (Top 5)", H2))
    if papers_df is not None and not papers_df.empty:
        pbullets = []
        for _, p in papers_df.iterrows():
            citation = _xml_escape(str(p.get("citation","")))
            year     = p.get("year")
            trial_id = _xml_escape(str(p.get("trial_id","")))
            pub_link = p.get("link","")
            trial_link = f"https://clinicaltrials.gov/study/{trial_id}" if trial_id else ""

            if pub_link:
                line = f"<a href='{pub_link}' color='blue'>{citation}</a>"
                if year: line += f" ({year})"
            else:
                line = citation + (f" ({year})" if year else "")

            if trial_id:
                line += f" — Related trial: <a href='{trial_link}' color='blue'>{trial_id}</a>"

            pbullets.append(ListItem(Paragraph(line, P), leftIndent=0))
        story.append(ListFlowable(pbullets, bulletType="bullet"))
    else:
        story.append(Paragraph("No linked papers were found for these trials.", P))

    story.append(Spacer(1, 0.25*inch))
    story.append(Paragraph("Note: This report is informational only and not medical advice.", P))

    doc.build(story)
    return buf.getvalue()


# ---------------- Locations ----------------
def _extract_locations(study: dict) -> Tuple[str, str]:
    """Return joined city-country pairs and deduped country list."""
    rec = _as_dict(study.get("protocolSection"))
    clm = _as_dict(rec.get("contactsLocationsModule"))
    locs = _as_list(clm.get("locations"))

    pairs = []
    countries = []

    for loc in locs:
        if not isinstance(loc, dict):
            continue

        # Try to extract city and country robustly
        city = (loc.get("city") or "").strip()
        country = (loc.get("country") or "").strip()

        fac = loc.get("facility")
        if isinstance(fac, dict):
            addr = _as_dict(fac.get("address"))
            city = city or fac.get("city") or addr.get("city") or ""
            country = country or fac.get("country") or addr.get("country") or ""

        if city and country:
            pairs.append(f"{city}, {country}")
        elif country:
            pairs.append(country)
        elif city:
            pairs.append(city)

        if country:
            countries.append(country)

    # Deduplicate while preserving order
    def _uniq(seq):
        seen, out = set(), []
        for v in seq:
            if v and v not in seen:
                seen.add(v)
                out.append(v)
        return out

    pairs_str = "; ".join(_uniq(pairs))
    countries_str = "; ".join(_uniq(countries))
    return pairs_str, countries_str

# --------------- Flatten fields (incl refs) ---------------
def _extract_flat_fields(study: dict) -> Dict[str, Any]:
    rec  = _as_dict(study.get("protocolSection"))
    idm  = _as_dict(rec.get("identificationModule"))
    dsg  = _as_dict(rec.get("designModule"))
    stat = _as_dict(rec.get("statusModule"))
    cond = _as_dict(rec.get("conditionsModule"))
    arms = _as_dict(rec.get("armsInterventionsModule"))
    outc = _as_dict(rec.get("outcomesModule"))
    desc = _as_dict(rec.get("descriptionModule"))
    elig = _as_dict(rec.get("eligibilityModule"))
    refs = _as_dict(rec.get("referencesModule"))

    nct = _clean_text(idm.get("nctId"))
    title = _clean_text(idm.get("briefTitle"))
    overall_status = _clean_text(stat.get("overallStatus"))

    phases = dsg.get("phases")
    phase = "; ".join([_clean_text(p) for p in phases]) if isinstance(phases, list) else _clean_text(phases)
    study_type = _clean_text(dsg.get("studyType"))

    conditions = cond.get("conditions") or []
    condition = "; ".join([_clean_text(c) for c in conditions])

    interventions = arms.get("interventions") or []
    intervention_names = []
    for it in interventions:
        if isinstance(it, dict):
            nm = _clean_text(it.get("name"))
            if nm: intervention_names.append(nm)
    intervention = "; ".join(intervention_names)

    primary_outcomes = outc.get("primaryOutcomes") or []
    po_names = []
    for po in primary_outcomes:
        if isinstance(po, dict):
            m = _clean_text(po.get("measure"))
            if m: po_names.append(m)
    primary_outcome = "; ".join(po_names)

    brief_summary = _clean_text(desc.get("briefSummary"))
    criteria = _clean_text(elig.get("eligibilityCriteria"))

    std_ages = elig.get("stdAges") or []   # e.g., ["ADULT", "OLDER_ADULT"] or includes "CHILD"
    min_age_years = _parse_age_to_years(_clean_text(elig.get("minimumAge")))
    max_age_years = _parse_age_to_years(_clean_text(elig.get("maximumAge")))
    sex_allowed   = _clean_text(elig.get("sex")) or "ALL"

    last_update = _clean_text(_as_dict(stat.get("lastUpdatePostDateStruct")).get("date"))
    start_date  = _clean_text(_as_dict(stat.get("startDateStruct")).get("date"))

    city, country = _extract_locations(study)

    # references
    def _year_from_citation(text: str) -> int:
        if not text: return 0
        m = re.search(r"(19|20)\d{2}", text)
        return int(m.group()) if m else 0

    references = []
    for ref in _as_list(refs.get("references")):
        if not isinstance(ref, dict): continue
        pmid = _clean_text(ref.get("pmid"))
        citation = _clean_text(ref.get("citation"))
        references.append({
            "pmid": pmid,
            "citation": citation,
            "year": _year_from_citation(citation),
            "link": (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "")
        })

    return {
        "trial_id": nct, "title": title, "status": overall_status, "phase": phase,
        "study_type": study_type, "condition": condition, "intervention": intervention,
        "primary_outcome": primary_outcome, "summary": brief_summary, "criteria": criteria,
        "city": city, "country": country, "last_update": last_update, "start_date": start_date,
        "min_age_years": min_age_years, "max_age_years": max_age_years, "sex_allowed": sex_allowed,
        "references": references,"std_ages": std_ages,
    }

# --------------- Fetch (no fields projection) ---------------
def _get_page(params: Dict[str, Any], max_retries: int = 3) -> dict:
    for attempt in range(max_retries):
        r = requests.get(CTGOV_V2_BASE, params=params, timeout=60)
        if r.status_code == 200:
            return r.json()
        time.sleep(0.6 * (attempt + 1))
    r.raise_for_status()

@st.cache_data(show_spinner=False, ttl=6*60*60)
def fetch_trials_v2(query: str, max_records: int = 1000) -> pd.DataFrame:
    page_size, total = 100, 0
    page_token = None
    rows = []

    while total < max_records:
        params = {"format": "json", "query.cond": query, "pageSize": page_size}
        if page_token:
            params["pageToken"] = page_token
        payload = _get_page(params)
        studies = payload.get("studies") or []
        if not studies:
            break

        for s in studies:
            flat = _extract_flat_fields(s)
            if not flat["trial_id"]: continue
            rows.append(flat)
            total += 1
            if total >= max_records: break

        page_token = payload.get("nextPageToken")
        if not page_token: break
        time.sleep(0.15)

    if not rows:
        return pd.DataFrame(columns=[
            "trial_id","title","status","phase","study_type","condition",
            "intervention","primary_outcome","summary","criteria","city","country",
            "last_update","start_date","min_age_years","max_age_years","sex_allowed","references"
        ])
    return pd.DataFrame(rows).drop_duplicates(subset=["trial_id"]).reset_index(drop=True)

# ---------------- Fit scoring ----------------
def _keyword_score(texts: List[str], keywords: List[str]) -> float:
    if not keywords: return 0.0
    hay = " ".join([t or "" for t in texts]).lower()
    uniq = sorted(set([k.strip().lower() for k in keywords if k.strip()]))
    hits = sum(1 for k in uniq if re.search(rf"\b{re.escape(k)}\b", hay))
    return round(hits / max(1, len(uniq)), 3)

def _eligibility_score(row: pd.Series, patient_age_years: float | None, patient_sex: str) -> float:
    checks, ok = 0, 0

    # AGE
    miny, maxy = row.get("min_age_years"), row.get("max_age_years")
    std = row.get("std_ages") or []
    has_bounds = _is_num(miny) or _is_num(maxy) or bool(std)

    if patient_age_years is not None and has_bounds:
        checks += 1
        # child gate
        if patient_age_years < 18 and not any(s.upper() == "CHILD" for s in std):
            age_ok = False
        else:
            lo = miny if _is_num(miny) else -1e9
            hi = maxy if _is_num(maxy) else 1e9
            age_ok = (lo <= patient_age_years <= hi)
        ok += 1 if age_ok else 0
        if not age_ok:
            # If age is explicitly outside bounds, eligibility is zero overall
            return 0.0

    # SEX
    allowed = (row.get("sex_allowed") or "ALL").upper()
    if patient_sex:
        checks += 1
        ok += 1 if (allowed in ("", "ALL") or allowed == patient_sex.upper()) else 0

    if checks == 0:
        return 0.5  # unknown -> neutral
    return round(ok / checks, 3)

def compute_fit(row: pd.Series, keywords: List[str], age_years: float | None, sex: str, kw_weight: float) -> float:
    kw = _keyword_score(
        [row.get("title",""), row.get("summary",""), row.get("criteria",""),
         row.get("intervention",""), row.get("primary_outcome","")],
        keywords
    )
    el = _eligibility_score(row, age_years, sex)
    kw_w = max(0.0, min(1.0, kw_weight)); el_w = 1.0 - kw_w
    return round(kw*kw_w + el*el_w, 3)

def ctgov_link(nct_id: str) -> str:
    return f"https://clinicaltrials.gov/study/{nct_id}"

# ----------------- UI -----------------
st.set_page_config(page_title="ALS Trials & Research Finder", layout="wide")
st.title("ALS – Live Trials & Research Finder")

with st.sidebar:
    st.markdown("---")
    st.header("Patient Profile")
    profile_free = st.text_area(
        "Describe the patient, including their age, gender, and any keywords about symptoms, treatments, or interests",
        height=150,
        placeholder="e.g., Female, Age 60, limb-onset ALS diagnosed 5 years ago. Presents Progressive Muscular Atrophy (PMA). Primary symptoms: dysarthria, moderate dysphagia; limb strength largely lost."
    )
    enforce_age = st.checkbox(
    "Age eligibility (exclude trials where age is out of range)",
    value=True,
    help="If checked, remove trials that do not accept the patient’s age. Uses min/max age and stdAges."
    )

    st.header("Filter Trials")
    MAX_RECORDS = 2000  # always fetch as much as the API allows (polite sleeps remain)
    KW_WEIGHT = 0.5     # 50% keyword relevance, 50% eligibility
    # Status filter (TERMINATED/WITHDRAWN always excluded)
    all_statuses = [
        "RECRUITING", "NOT_YET_RECRUITING", "ENROLLING_BY_INVITATION", "ACTIVE_NOT_RECRUITING", "COMPLETED", 
        "UNKNOWN", "AVAILABLE"
    ]
    default_statuses = ["RECRUITING", "NOT_YET_RECRUITING"]
    chosen_statuses = st.multiselect(
        "Show these trials statuses:",
        options=all_statuses, default=default_statuses,
        help="Excluded from this list: Suspended, Not Available, Terminated and Withdrawn."
    )
    run = st.button("▶️ Run Search")

    # If clicked once, remember we've run
    if run:
        st.session_state.has_run = True

    st.markdown("---")

    st.info(
        "**About this app** \n\n"
        "This tool helps you explore **ALS / MND (Motor Neuron Disease)** research and clinical trials.\n\n"
        "You can enter a short **Patient Profile** in plain language to describe age, gender, "
        "and any keywords about symptoms or treatments.\n\n"
        "The app searches live data from **ClinicalTrials.gov**, highlights trials that might be a good fit, "
        "and lists recent related papers.\n\n"
        "ℹ️ **Note:** This is for **information only** and not medical advice."
    )

if run:
    # --- Compute ONCE when the user clicks Run ---
    age, sex, patient_city, patient_country, keywords = parse_patient_profile_free_text(profile_free)
    if patient_country: keywords.append(patient_country.lower())
    if patient_city: keywords.append(patient_city.lower())

    with st.spinner("Fetching ALS trials from ClinicalTrials.gov…"):
        df = fetch_trials_v2(DEFAULT_QUERY, max_records=MAX_RECORDS)

    # Hard exclude TERMINATED / WITHDRAWN / SUSPENDED / NO_LONGER_AVAILABLE
    hard_exclude = {"TERMINATED", "WITHDRAWN", "SUSPENDED", "NO_LONGER_AVAILABLE"}
    if not df.empty:
        df = df[~df["status"].isin(hard_exclude)]

    # Apply chosen statuses
    if chosen_statuses:
        df = df[df["status"].isin(set(chosen_statuses))]

    # Age filter (if enabled)
    def _accepts_child(std_ages: list[str]) -> bool:
        return any(s.upper() == "CHILD" for s in (std_ages or []))
    def _in_age_range(row, age_years: float | None) -> bool:
        if age_years is None: return True
        miny, maxy = row.get("min_age_years"), row.get("max_age_years")
        std = row.get("std_ages") or []
        if age_years < 18 and not _accepts_child(std):
            return False
        lo = miny if _is_num(miny) else -1e9
        hi = maxy if _is_num(maxy) else 1e9
        return lo <= age_years <= hi

    if enforce_age and not df.empty:
        before = len(df)
        df = df[df.apply(lambda r: _in_age_range(r, float(age) if age is not None else None), axis=1)]
        st.caption(f"🔎 Age filter active: excluded {before - len(df)} trial(s) that don’t allow this age.")

    # Fit score + sort
    if not df.empty:
        df["fit_score"] = df.apply(
            lambda r: compute_fit(
                r, keywords, float(age) if age is not None else None, sex or "", KW_WEIGHT
            ),
            axis=1
        )
        def _date_key(s: str) -> float:
            try:
                y, m, d = [int(x) for x in s.split("-")]
                return y*10000 + m*100 + d
            except Exception:
                return 0.0
        df["_k"] = df["last_update"].map(_date_key)
        df = df.sort_values(by=["fit_score", "_k"], ascending=[False, False]).drop(columns=["_k"])

    # 🔒 Persist everything needed for future reruns
    st.session_state.df = df
    st.session_state.keywords = keywords
    st.session_state.profile = {"age": age, "sex": sex, "city": patient_city, "country": patient_country}
    st.session_state.has_run = True
else:
    # --- Hydrate from session on toggles/downloads ---
    if not st.session_state.has_run:
        st.info("Fill in the Patient Profile and click **Run Search**.")
        st.stop()
    df = st.session_state.df
    short = st.session_state.short
    papers = st.session_state.papers
    keywords = st.session_state.keywords
    age = st.session_state.profile["age"]
    sex = st.session_state.profile["sex"]
    patient_city = st.session_state.profile["city"]
    patient_country = st.session_state.profile["country"]


# ---------------- Showing results: Keyword summary + # of ALS Trials ----------------
st.info(
    f"**Found {len(df):,} ALS trial(s) after filters.**  \n"
    f"**Keywords extracted:** {', '.join(sorted(set(keywords))) if keywords else '_None detected_'}"
)

# ----------- Output 1: Caregiver Intelligence Report (trials first) -----------
st.subheader("Caregiver Intelligence Report (One-Page Summary)")

# profile recap + short fit_score explanation
parts = []
if age is not None: parts.append(f"Age **{age}**")
if sex: parts.append(f"Sex **{sex}**")
if patient_city or patient_country:
    where = ", ".join([w for w in [patient_city, patient_country] if w])
    parts.append(f"Location **{where}**")
if keywords:
    parts.append("Keywords **" + ", ".join(sorted(set(keywords))) + "**")

st.markdown(
    f"**Patient Profile:** {(' • ').join(parts) if parts else '_not provided_'}  \n"
    "**What is fit_score?** A simple 0–1 score that blends **eligibility** (age/sex rules in the trial) "
    "and **keyword relevance** (your terms appearing in the trial’s title/summary/criteria/interventions/outcomes). "
    "Weight is 50/50, it helps sort options; it is **not medical advice**."
)

def shortlist_trials(trials_df: pd.DataFrame, n: int = 6) -> pd.DataFrame:
    prefer = {"RECRUITING": 0, "NOT_YET_RECRUITING": 1}
    def prio(s): return prefer.get((s or "").upper(), 9)
    tmp = trials_df.copy()
    tmp["prio"] = tmp["status"].map(prio)
    tmp = tmp.sort_values(by=["prio", "fit_score"], ascending=[True, False]).head(n)
    return tmp.drop(columns=["prio"])

short = shortlist_trials(df, n=6)

if short.empty:
    st.write("_No trials matched your current filters._ Try changing status filters or profile.")
else:
    for _, r in short.iterrows():
        # quick keyword-hit helper
        def _hits(texts, kws):
            hay = " ".join([t or "" for t in texts]).lower()
            return sum(1 for k in set(kws) if k and re.search(rf"\b{re.escape(k)}\b", hay))

        hitn = _hits(
            [r.get("title",""), r.get("summary",""), r.get("criteria",""),
             r.get("intervention",""), r.get("primary_outcome","")],
            keywords
        )

        # --- WHY this might fit: eligibility details (age, age groups, sex) ---
        why = []
        if hitn:
            why.append(f"matched **{hitn}** of your keywords")

        elig = []
        miny = r.get("min_age_years")
        maxy = r.get("max_age_years")
        std  = r.get("std_ages") or []   # e.g., ["ADULT","OLDER_ADULT"] or includes "CHILD"

        if _is_num(miny):
            elig.append(f"min age {int(miny)}y")
        if _is_num(maxy):
            elig.append(f"max age {int(maxy)}y")
        if std:
            # Pretty print: "Child, Adult" instead of all-caps
            elig.append("age groups: " + ", ".join(s.title() for s in std))

        sa = (r.get("sex_allowed") or "").upper()
        if sa and sa != "ALL":
            elig.append(f"sex allowed: {sa}")

        if elig:
            why.append("eligibility: " + ", ".join(elig))

        # Sites (already paired elsewhere into "City, Country" items; fallback if missing)
        where = r.get("city") or r.get("country") or "Location TBD"

        st.markdown(f"""
- **[{r['title']}]({ctgov_link(r['trial_id'])})**  
  Status: **{r['status']}** • Phase: **{r.get('phase') or 'N/A'}** • Type: **{r.get('study_type') or 'N/A'}**  
  Sites: {where} • Last update: {r.get('last_update') or 'N/A'} • **fit_score: {r.get('fit_score', 0):.3f}**  
  _Why this might fit:_ {("; ".join(why) if why else "profile/keyword relevance")}.
        """.strip())

# ----------- Output 2: Recent Papers Likely Relevant (Top 5) ------------------
st.subheader("Recent Papers Likely Relevant (Top 5)")

def gather_papers(trials_df: pd.DataFrame, keywords: List[str]) -> pd.DataFrame:
    rows = []
    for _, r in trials_df.iterrows():
        for ref in (r.get("references") or []):
            citation = ref.get("citation","")
            link = ref.get("link","")
            year = ref.get("year", 0)
            hits = 0
            if keywords:
                hay = (citation + " " + (r.get("title") or "")).lower()
                hits = sum(1 for k in set(keywords) if k and re.search(rf"\b{re.escape(k)}\b", hay))
            score = (year / 2100.0) + (0.3 * hits)
            rows.append({
                "score": round(score,3), "year": year, "citation": citation,
                "link": link, "trial_id": r["trial_id"], "trial_title": r["title"]
            })
    if not rows:
        return pd.DataFrame(columns=["score","year","citation","link","trial_id","trial_title"])
    dfp = pd.DataFrame(rows)
    dfp["key"] = dfp["citation"].fillna("")
    return dfp.sort_values(by=["score","year"], ascending=[False, False]).drop_duplicates(subset=["key"]).head(5)

papers = gather_papers(df, keywords)

if papers.empty:
    st.write("No attached study references were found in these trials.")
else:
    for i, row in papers.reset_index(drop=True).iterrows():
        line = f"**{i+1}. {row['citation']}**"
        if row["year"]: line += f" ({row['year']})"
        if row["link"]: line += f" — [PubMed]({row['link']})"
        line += f" — Related trial: [{row['trial_id']}]({ctgov_link(row['trial_id'])})"
        st.markdown(f"- {line}")

st.markdown("---")

# ==== A) Optional: show full table + CSV export ====
show_table = st.toggle("Show full results table")

# Columns for the table export (the table has its own built-in download)
export_cols = [
    "trial_id","title","status","phase","study_type","country","city",
    "last_update","start_date","min_age_years","max_age_years","sex_allowed",
    "fit_score","condition","intervention","primary_outcome","summary","criteria"
]
export_cols = [c for c in export_cols if c in df.columns]

if show_table and not df.empty:
    st.dataframe(df[export_cols], use_container_width=True, height=480)

# CSV download (persists because df is from session_state)
if not df.empty:
    csv_bytes = df[export_cols].to_csv(index=False).encode("utf-8")
    st.download_button(
        "Download Trials as CSV",
        data=csv_bytes,
        file_name="als_trials_results.csv",
        mime="text/csv"
    )

# ==== B) Export the one-page report (no table) as PDF ====
try:
    pdf_bytes = build_pdf_report(
        short_df=short,
        papers_df=papers,
        age=age, sex=sex,
        patient_city=patient_city,
        patient_country=patient_country,
        keywords=keywords
    )
    st.download_button(
        "Download Caregiver Intelligence Report (PDF)",
        data=pdf_bytes,
        file_name="ALS_Caregiver_Intelligence_Report.pdf",
        mime="application/pdf",
        disabled=short.empty
    )
except Exception as e:
    st.warning(f"PDF export unavailable: {e}")


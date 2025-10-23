# 🧠 ALS Trials & Research Finder

This Streamlit app helps caregivers and patients explore **ALS (Amyotrophic Lateral Sclerosis) / MND** clinical trials in real time, using data from [ClinicalTrials.gov](https://clinicaltrials.gov).  
It analyzes plain-language patient profiles, ranks trials by eligibility and relevance, and generates a downloadable **Caregiver Intelligence Report (PDF)**.

---

## 🚀 Features

- 🔍 **Live data** from ClinicalTrials.gov  
- 🧩 **Patient profile parsing** (age, sex, keywords, location)  
- ⚖️ **Fit score** combining eligibility and keyword relevance  
- 📄 **PDF report** with clickable ClinicalTrials.gov and PubMed links  
- 📊 **CSV export** for full trial data  
- 🧠 **Informational tool** to support research exploration (not medical advice)

---

## 🛠️ Installation

### 1. Clone the repo
```bash
git clone https://github.com/<your-username>/als-trials-app.git
cd als-trials-app
```

### 2. Create and activate a virtual environment
```bash
# Windows
python -m venv .venv
.\.venv\Scripts\activate

# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies
```bash
pip install -r requirements.txt
```

---

## ▶️ Usage

Run the app locally:
```bash
streamlit run als_app.py
```

Then open the link shown in your terminal

1. Enter a short **patient description** (e.g. “Female, 58, limb-onset ALS diagnosed 3 years ago…”).  
2. Click **Run Search**.  
3. View the top matching trials and related papers.  
4. Download your **Caregiver Intelligence Report (PDF)** or **full results (CSV)**.


---

## ⚠️ Disclaimer

This app is for **informational and research purposes only** and does **not** provide medical advice, diagnosis, or treatment recommendations.  
Always consult a qualified healthcare professional before making any clinical decisions.

---

## 📄 License

MIT © 2025 [Eva Hernandez](https://github.com/quicksparrow)

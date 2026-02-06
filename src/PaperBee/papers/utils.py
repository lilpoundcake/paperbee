from datetime import date, datetime
from time import sleep
from typing import List, Optional, Union
from urllib.parse import quote_plus

import defusedxml.ElementTree as ET
import pandas as pd
import requests


# =========================
# Utilities
# =========================

def parse_date(date_str: Union[str, date]) -> date:
    if isinstance(date_str, date):
        return date_str
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError as err:
        raise ValueError(f"Invalid date format: {date_str}. Expected YYYY-MM-DD.") from err


# =========================
# DOI lookup (robust)
# =========================

class PubMedClient:
    @staticmethod
    def get_doi_from_title(
        title: str,
        seconds_to_wait: float = 0.2,
        ncbi_api_key: Optional[str] = None,
        n_retries: int = 3,
    ) -> Optional[str]:

        if not title:
            return None

        api_key = f"&api_key={ncbi_api_key}" if ncbi_api_key else ""
        base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"

        search_url = (
            f"{base}esearch.fcgi?db=pubmed&term={requests.utils.quote(title)}"
            f"&retmode=json{api_key}"
        )

        pubmed_id = None

        # ---- SEARCH ----
        for attempt in range(n_retries):
            try:
                r = requests.get(search_url, timeout=(5, 10))
                r.raise_for_status()
                data = r.json()
                ids = data.get("esearchresult", {}).get("idlist", [])
                if not ids:
                    return None
                pubmed_id = ids[0]
                break
            except Exception as e:
                sleep(seconds_to_wait * (2 ** attempt))
        else:
            return None

        sleep(seconds_to_wait)

        # ---- FETCH ----
        fetch_url = f"{base}efetch.fcgi?db=pubmed&id={pubmed_id}&retmode=xml"

        for attempt in range(n_retries):
            try:
                r = requests.get(fetch_url, timeout=(5, 15))
                r.raise_for_status()

                root = ET.fromstring(r.content)
                for el in root.findall(".//ELocationID"):
                    if el.attrib.get("EIdType") == "doi" and el.text:
                        return el.text.strip()

                return None

            except Exception:
                sleep(seconds_to_wait * (2 ** attempt))

        # ⬅️ КЛЮЧЕВОЕ: не падаем
        return None



# =========================
# Articles processing
# =========================

class ArticlesProcessor:
    def __init__(self, articles: List[dict], today_str: str) -> None:
        self.articles = pd.DataFrame.from_dict(articles)
        self.today_str = today_str

    def process(self) -> pd.DataFrame:
        self._filter_columns()
        self._extract_doi()
        self._set_dates()
        self._determine_preprint()
        self._rename_and_finalize()
        return self.articles

    def _filter_columns(self) -> None:
        columns = ["databases", "publication_date", "title", "keywords", "url"]
        if self.articles.empty:
            self.articles = pd.DataFrame(columns=columns)
        else:
            self.articles = self.articles[[c for c in columns if c in self.articles.columns]]

    def _extract_doi(self) -> None:
        def safe(url):
            if not isinstance(url, str):
                return None
            i = url.find("10.")
            return url[i:] if i != -1 else None

        self.articles["DOI"] = self.articles["url"].apply(safe)

    def _set_dates(self) -> None:
        self.articles["Date"] = self.today_str
        self.articles["PostedDate"] = self.articles["publication_date"]

    def _determine_preprint(self) -> None:
        def is_preprint(dbs):
            if not dbs:
                return "TRUE"
            if isinstance(dbs, str):
                return "FALSE" if "PubMed" in dbs else "TRUE"
            return "FALSE" if "PubMed" in dbs else "TRUE"

        self.articles["IsPreprint"] = self.articles["databases"].apply(is_preprint)

    def _rename_and_finalize(self) -> None:
        # гарантируем наличие source-полей
        for src in ["title", "keywords", "url"]:
            if src not in self.articles.columns:
                self.articles[src] = None

        def format_keywords(kws):
            if not kws:
                return ""
            if isinstance(kws, str):
                return kws
            return ", ".join(k[2:] if isinstance(k, str) and len(k) > 2 else str(k) for k in kws)

        self.articles["Title"] = self.articles["title"].fillna("")
        self.articles["Keywords"] = self.articles["keywords"].apply(format_keywords)
        self.articles["URL"] = self.articles["url"].fillna("")
        self.articles["Preprint"] = None

        final_cols = [
            "DOI",
            "Date",
            "PostedDate",
            "IsPreprint",
            "Title",
            "Keywords",
            "Preprint",
            "URL",
        ]

        # 🔥 КЛЮЧЕВОЕ МЕСТО
        for col in final_cols:
            if col not in self.articles.columns:
                self.articles[col] = None

        self.articles = self.articles[final_cols]



# =========================
# Zotero integration
# =========================

class ZoteroClient:
    def __init__(self, config: dict):
        self.enabled = bool(config.get("enabled", False))
        if not self.enabled:
            return

        self.api_key = config["api_key"]
        self.library_type = config.get("library_type", "user")
        self.library_id = config.get("user_id") or config.get("group_id")

        self.base_url = f"https://api.zotero.org/{self.library_type}s/{self.library_id}/items"

        self.headers = {
            "Zotero-API-Key": self.api_key,
            # Zotero expects JSON and uses API versioning via headers
            "Content-Type": "application/json",
            "Zotero-API-Version": "3",
        }

    def push_articles(self, df: pd.DataFrame) -> None:
        if not self.enabled or df.empty:
            return

        items = []
        for _, row in df.iterrows():
            item = {
                "itemType": "journalArticle",
                "title": row["Title"],
                "url": row["URL"],
                "DOI": row["DOI"],
                "abstractNote": "",
                "tags": [{"tag": k.strip()} for k in row["Keywords"].split(",") if k.strip()],
            }
            items.append(item)

        r = requests.post(
            self.base_url,
            headers=self.headers,
            # Zotero create-items endpoint expects a JSON array of items
            json=items,
            timeout=15,
        )

        if not r.ok:
            print("Zotero upload failed:", r.status_code, r.text)
            return

        # Helpful confirmation in CLI logs
        print(f"Zotero upload succeeded: {len(items)} item(s).")

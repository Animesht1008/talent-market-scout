"""Deterministic location -> country evidence for every supported Adzuna market (see config.COUNTRY_CURRENCY).
Used (a) as primary evidence in validation (it outranks the LLM's guess) and (b) as the fallback when the LLM is down."""
import re
import unicodedata
from typing import Optional

_US_STATES = ["alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida", "georgia", "hawaii",
              "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan",
              "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico", "new york",
              "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota",
              "tennessee", "texas", "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming", "district of columbia"]

COUNTRY_HINTS: dict[str, list[str]] = {
    "in": ["raipur", "mysore", "mysuru", "vadodara", "uttar pradesh", "west bengal", "chhattisgarh", "india", "bangalore", "bengaluru", "mumbai", "delhi", "new delhi", "hyderabad", "pune", "chennai", "kolkata", "gurgaon", "gurugram", "noida",
           "ahmedabad", "bhopal", "indore", "jaipur", "kochi", "lucknow", "chandigarh", "coimbatore", "nagpur", "surat", "visakhapatnam",
           "thiruvananthapuram", "bhubaneswar", "karnataka", "maharashtra", "tamil nadu", "telangana", "kerala", "gujarat", "madhya pradesh", "rajasthan"],
    "us": ["america", "silicon valley", "usa", "us", "united states", "united states of america", "washington dc", "los angeles", "chicago", "houston", "phoenix", "philadelphia",
           "san antonio", "san diego", "dallas", "san jose", "austin", "jacksonville", "fort worth", "columbus", "charlotte", "san francisco",
           "indianapolis", "seattle", "denver", "boston", "el paso", "nashville", "detroit", "portland", "las vegas", "atlanta", "miami", "minneapolis",
           "raleigh", "pittsburgh", "tampa", "orlando", "sacramento", "salt lake city", "kansas city", "cleveland"] + _US_STATES,
    "gb": ["uk", "united kingdom", "great britain", "britain", "england", "scotland", "wales", "northern ireland", "london", "manchester", "leeds",
           "glasgow", "edinburgh", "bristol", "liverpool", "sheffield", "cardiff", "belfast", "nottingham", "leicester"],   # Birmingham/Newcastle are left out on purpose: ambiguous, so we ask
    "ca": ["halifax", "mississauga", "saskatoon", "kitchener", "canada", "toronto", "vancouver", "montreal", "montréal", "calgary", "ottawa", "edmonton", "winnipeg", "ontario", "quebec", "québec",
           "british columbia", "alberta", "manitoba", "nova scotia", "saskatchewan", "new brunswick"],
    "au": ["gold coast", "australia", "sydney", "melbourne", "brisbane", "perth", "adelaide", "canberra", "new south wales", "queensland", "tasmania",
           "western australia", "south australia"],
    "sg": ["singapore"],
    "de": ["nuremberg", "hanover", "germany", "deutschland", "berlin", "munich", "münchen", "hamburg", "frankfurt", "cologne", "köln", "stuttgart", "düsseldorf", "dusseldorf",
           "leipzig", "dresden", "bavaria", "bayern"],
    "fr": ["grenoble", "ile-de-france", "france", "paris", "lyon", "marseille", "toulouse", "nice", "nantes", "bordeaux", "lille", "strasbourg", "montpellier", "rennes"],
    "nl": ["nederland", "delft", "netherlands", "the netherlands", "holland", "amsterdam", "rotterdam", "utrecht", "the hague", "den haag", "eindhoven", "groningen"],
    "at": ["austria", "österreich", "osterreich", "vienna", "wien", "salzburg", "graz", "linz", "innsbruck"],
    "es": ["catalonia", "andalusia", "spain", "españa", "espana", "madrid", "barcelona", "valencia", "seville", "sevilla", "bilbao", "málaga", "malaga", "zaragoza"],
    "it": ["venice", "lombardy", "italy", "italia", "rome", "roma", "milan", "milano", "turin", "torino", "naples", "napoli", "florence", "firenze", "bologna", "genoa"],
    "pl": ["cracow", "katowice", "szczecin", "poland", "polska", "warsaw", "warszawa", "krakow", "kraków", "wroclaw", "wrocław", "gdansk", "gdańsk", "poznan", "poznań", "lodz", "łódź"],
    "br": ["campinas", "fortaleza", "brazil", "brasil", "são paulo", "sao paulo", "rio de janeiro", "brasília", "brasilia", "belo horizonte", "curitiba", "porto alegre", "salvador", "recife"],
    "mx": ["cdmx", "jalisco", "nuevo leon", "mexico", "méxico", "mexico city", "ciudad de méxico", "guadalajara", "monterrey", "puebla", "tijuana", "cancun", "cancún", "querétaro", "queretaro"],
    "nz": ["new zealand", "auckland", "wellington", "christchurch", "dunedin", "queenstown", "tauranga"],
    "za": ["stellenbosch", "south africa", "johannesburg", "cape town", "durban", "pretoria", "port elizabeth", "gqeberha", "bloemfontein", "sandton"],
}


def _ascii_lower(text: str) -> str:
    """Lower-case and strip accents so 'München', 'São Paulo', 'Kraków' match their plain-ASCII forms."""
    return "".join(c for c in unicodedata.normalize("NFKD", (text or "").lower()) if not unicodedata.combining(c))


_NORMALISED = [(code, [_ascii_lower(h) for h in hints]) for code, hints in COUNTRY_HINTS.items()]


def guess_country(location: Optional[str]) -> Optional[str]:
    """Country code for a free-text location, or None (then the agent asks instead of guessing).
    Read like an address: the LAST comma-separated part is the strongest evidence ("Paris, Texas" -> us), earlier parts are used only
    if the last gives nothing ("Austin, TX" -> us via Austin); within a part the LONGEST matching hint wins ("New Mexico" -> us).
    Accent-insensitive. Names that exist in two supported markets (Birmingham, Newcastle, Cambridge) are deliberately not hinted."""
    parts = [p.strip() for p in _ascii_lower(location).split(",") if p.strip()]
    for part in reversed(parts):
        best = None
        for code, hints in _NORMALISED:
            for h in hints:
                if re.search(rf"(?<!\w){re.escape(h)}(?!\w)", part) and (best is None or len(h) > best[1]):
                    best = (code, len(h))
        if best:
            return best[0]
    return None

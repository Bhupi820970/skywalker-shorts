"""BiBi rule (Dec 4, 2026, t130u): Skywalker posts only English-language content: anime, movies, web series,
cartoons and games. No Hindi / Bollywood / South Indian titles, in plans, refills, clip requests or backups."""
import re

_BAD = re.compile(r"\b(bollywood\w*|tollywood|kollywood|sandalwood|south ?india\w*|southindianmovies|hindi|hinglish|"
                  r"telugu|tamil|kannada|malayalam|punjabi|desi|srk|shahrukh|salman ?khan|prabhas|allu ?arjun|"
                  r"yrf|t-series|tseries|zee ?music)\b", re.I)


def is_non_english(t: dict | None) -> bool:
    if not isinstance(t, dict):
        return False
    if (t.get("pillar") or "").lower() in ("bollywood", "south"):
        return True
    if (t.get("market") or "").upper() == "IN" or (t.get("dialogue_lang") or "en").lower() not in ("en", ""):
        return True
    blob = " ".join(str(t.get(k) or "") for k in ("slug", "words", "title", "description"))
    blob += " " + " ".join(str(x) for x in (t.get("tags") or []) + (t.get("official_channels") or []))
    return bool(_BAD.search(blob))


def keep_english(items):
    return [t for t in (items or []) if not is_non_english(t)]

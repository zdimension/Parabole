"""One CSV per word aligned in the collation of the 1879 edition (verses 11 to 32).

    python export_mots_1879.py

For each French word that labels a collation column (<app type="...">), writes
5_mots_1879/<word>.csv with one row per dialect form: the form, the verse, the
parabole and its place (the first place the parabole cites in the TEI: the
settlement, otherwise the region), with its coordinates from coordonnees_geonames.csv.

In several collations, witness numbers from 74 on do not follow those of the TEI,
and a few identifiers differ (fran-1270, poit-1241...). So each witness is checked
against the verse text in the TEI and, if needed, matched to the parabole whose
text is closest to its own.
"""
import csv
import difflib
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
COLLATIONS = HERE.parent / "3_collation" / "collation_edition1879" / "collation_xml"
TEI = HERE.parent / "2_ProductionTEI" / "tei" / "TEI_parabole_1879.xml"
COORDINATES = HERE / "coordonnees_geonames.csv"
OUTPUT_DIR = HERE / "5_mots_1879"

T = "{http://www.tei-c.org/ns/1.0}"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"

type Location = tuple[str, str, str]  # (place name, place_type, GeoNames id)


def letters(text: str) -> str:
    """Text reduced to its lowercase letters, to compare two versions."""
    return re.sub(r"[\W\d_]+", "", unicodedata.normalize("NFC", text).lower())


def text_without(element: ET.Element, excluded: tuple[str, ...] = (T + "num", T + "fw", T + "note")) -> str:
    parts = [element.text or ""]
    for child in element:
        if child.tag not in excluded:
            parts.append(text_without(child, excluded))
        parts.append(child.tail or "")
    return "".join(parts)


def read_tei() -> tuple[dict[str, Location], dict[tuple[str, str], str]]:
    """-> {parabole: (place, place_type, geonames)}, {(parabole, verse): letters of the verse}"""
    root = ET.parse(TEI).getroot()
    places = {p.get(XML_ID): p for p in root.iter(T + "place")}
    locations: dict[str, Location] = {}
    verses: dict[tuple[str, str], str] = {}
    for div in root.iter(T + "div"):
        if div.get("type") != "parabole":
            continue
        parabole = div.get(XML_ID, "")
        for p in div.findall(T + "p[@n]"):
            verses[parabole, p.get("n", "")] = letters(text_without(p))
        if corresp := div.get("corresp"):
            place = places[corresp.split()[0].lstrip("#")]
            for place_type in ("settlement", "region"):
                el = place.find(T + place_type)
                if el is not None and (el.findtext(T + "idno") or "").strip():
                    name = " ".join(el.findtext(T + "name", "").split())
                    locations[parabole] = (name, place_type, el.findtext(T + "idno", "").strip())
                    break
    return locations, verses


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def match_witnesses(texts: dict[str, str], tei_verses: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Matches the collation witnesses ("10-arto-1238") to the TEI paraboles
    ("arto-1238-10") by the text of the verse.
    -> {witness: parabole}, [unmatched witnesses]"""
    matched: dict[str, str] = {}
    to_check: list[str] = []
    for witness, text in texts.items():
        number, language = witness.split("-", 1)
        expected = f"{language}-{number}"
        if expected in tei_verses and similarity(text, tei_verses[expected]) >= 0.8:
            matched[witness] = expected
        else:
            to_check.append(witness)

    # For the others, among the still-free paraboles with the closest texts: the one
    # named by the identifier if it is there (verse split differently in the collation),
    # otherwise a parabole that clearly stands out (on a tie, the one in the same language).
    scores = {w: sorted(((similarity(texts[w], v), p) for p, v in tei_verses.items()), reverse=True)
              for w in to_check}
    unmatched: list[str] = []
    for witness in sorted(to_check, key=lambda w: -scores[w][0][0]):
        number, language = witness.split("-", 1)
        free = [(s, p) for s, p in scores[witness] if p not in matched.values()]
        best = free[0][0] if free else 0
        close = [p for s, p in free if s >= best - 0.1]
        if f"{language}-{number}" in close and best >= 0.6:
            matched[witness] = f"{language}-{number}"
            continue
        if len(close) > 1:
            close = [p for p in close if p.rsplit("-", 1)[0] == language]
        if best >= 0.75 and len(close) == 1:
            matched[witness] = close[0]
        else:
            unmatched.append(witness)
    return matched, unmatched


def file_name(word: str) -> str:
    name = re.sub(r"[^\w'’-]+", "-", word).strip("-")
    return name + "_" if name in ("aux", "con", "nul", "prn") else name  # reserved names on Windows


def main() -> None:
    locations, tei_verses = read_tei()
    with open(COORDINATES, encoding="utf-8") as f:
        coordinates = {r["geonames"]: (r["longitude"], r["latitude"])
                       for r in csv.DictReader(f) if r["longitude"] and r["latitude"]}

    rows: defaultdict[str, list[dict[str, str]]] = defaultdict(list)  # word -> CSV rows
    reassigned: list[tuple[str, str, str]] = []  # (verse, witness, parabole)
    ignored: list[tuple[str, str]] = []  # (verse, witness)
    for file in sorted(COLLATIONS.glob("collation_[0-9]*.xml"), key=lambda f: int(f.stem.split("_")[1])):
        verse = file.stem.split("_")[1]
        apps = ET.parse(file).getroot().findall("app")

        texts: defaultdict[str, str] = defaultdict(str)  # text of each witness, to match it to the TEI
        for app in apps:
            for rdg in app.findall("rdg"):
                for witness in rdg.get("wit", "").split():
                    texts[witness.lstrip("#")] += rdg.text or ""
        verse_tei = {p: v for (p, n), v in tei_verses.items() if n == verse}
        matched, unmatched = match_witnesses({w: letters(x) for w, x in texts.items()}, verse_tei)
        reassigned += [(verse, w, p) for w, p in matched.items() if p != "-".join(w.split("-")[1:] + w.split("-")[:1])]
        ignored += [(verse, w) for w in unmatched]

        occurrences: defaultdict[str, int] = defaultdict(int)
        for app in apps:
            word = " ".join((app.get("type") or "").split()).lower()
            if word == "nan" or not re.search(r"[^\W\d_]", word):  # columns without a French word
                continue
            occurrences[word] += 1
            n = occurrences[word]
            for rdg in app.findall("rdg"):
                form = " ".join((rdg.text or "").split())
                for witness in rdg.get("wit", "").split():
                    parabole = matched.get(witness.lstrip("#"))
                    if not form or parabole not in locations:
                        continue
                    place, place_type, geonames = locations[parabole]
                    lon, lat = coordinates.get(geonames, ("", ""))
                    rows[word].append({
                        "mot": form, "verset": verse if n == 1 else f"{verse}-{n}",
                        "parabole": parabole, "lieu": place, "place_type": place_type,
                        "geonames": geonames, "longitude": lon, "latitude": lat,
                    })

    OUTPUT_DIR.mkdir(exist_ok=True)
    for old in OUTPUT_DIR.glob("*.csv"):
        old.unlink()
    for word, word_rows in rows.items():
        with open(OUTPUT_DIR / f"{file_name(word)}.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(word_rows[0]))
            writer.writeheader()
            writer.writerows(word_rows)

    print(f"{len(rows)} mots écrits dans {OUTPUT_DIR.name}/")
    no_place = sorted({p for p, _ in tei_verses} - set(locations))
    print(f"Paraboles sans lieu dans le TEI (ignorées) : {', '.join(no_place)}")
    no_coords = sorted({(name, g) for name, _, g in locations.values() if g not in coordinates})
    for name, g in no_coords:
        print(f"Pas de coordonnées pour {name} ({g}) : à compléter dans {COORDINATES.name}")
    print(f"{len(reassigned)} témoins rattachés à une autre parabole que leur identifiant, d'après leur texte :")
    for verse, witness, parabole in reassigned:
        print(f"  v{verse} {witness} -> {parabole}")
    print(f"{len(ignored)} témoins ignorés faute de parabole au texte assez proche :")
    for verse, witness in ignored:
        print(f"  v{verse} {witness}")


if __name__ == "__main__":
    main()

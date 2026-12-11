"""Local server for the interactive map.

    python server.py [port] [--host=ADDRESS] [--no-open]     then open http://localhost:8000

Listens on every interface unless --host is given (--host=127.0.0.1 behind a reverse proxy).

Serves the interface (static/ folder) and the CSV files of 4_visualisation_carte,
and proxies (with a disk cache) the ALF maps digitized by CartoDialect.
"""
import csv
import io
import json
import re
import sys
import threading
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal, TypedDict
from urllib.parse import parse_qs, urlparse

import georef

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent  # 4_visualisation_carte
CSV_DIRS = ["1_import_qgis", "4_analyses", "5_mots_1879"]
CACHE = HERE / "cache"
TEI_1879 = DATA_DIR.parent / "2_ProductionTEI" / "tei" / "TEI_parabole_1879.xml"
CARTODIALECT = "https://lig-tdcge.imag.fr/"
API = CARTODIALECT + "eclats5AppsBackEnd/"
DZC = CARTODIALECT + "steamer/eclats/cartesALF/DZC/"

georef_lock = threading.Lock()


class Dataset(TypedDict):
    """A CSV file, as sent to the interface (static/app.js)."""
    columns: list[str]
    rows: list[dict[str, str]]


class CartoDialectMap(TypedDict):
    """An ALF map, as returned by CartoDialect's findAllMaps."""
    mapId: str  # "0722", "0044A"...
    mapIdentifier: str  # number printed on the map: "722", "44A"...
    mapIndex: int  # order of the maps in the atlas
    name: str  # "CarteALF0722"
    mapTitle: str  # "JEUNES"
    contextualizedTitle: str  # "jeunes (quand nous étions - )"
    booklet: str  # number of the atlas fascicle the map was published in: "16"
    width: int  # scan size in pixels, but swapped: width is the height of the DZI image
    height: int
    mapTiffFormat: str  # URL of the TIFF scan
    imageLink: str  # URL of the DZI descriptor (.xml)
    bnfLinks: dict[str, str]  # word -> data.bnf.fr URI, often empty


class AlfMap(TypedDict):
    """An ALF map, as sent to the interface."""
    id: str  # CartoDialect id, e.g. "0722" or "0044A"
    number: str  # number printed on the map
    title: str
    context_title: str
    image: str  # DZI image name


def fetch_cached(url: str, file: Path) -> bytes:
    """Downloads `url` once, then reads it back from disk."""
    file = CACHE / file
    if not file.exists():
        req = urllib.request.Request(url, headers={"User-Agent": "parabole-carte-interactive"})
        data = urllib.request.urlopen(req, timeout=60).read()
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_name(f"{file.name}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(file)
    return file.read_bytes()


def read_dzc(path: str) -> bytes:
    return fetch_cached(DZC + path, Path("dzc") / path)


def read_api(query: str, file: str) -> Any:
    return json.loads(fetch_cached(API + query, Path("api") / file))


def list_csv() -> list[str]:
    return sorted(
        (p.relative_to(DATA_DIR).as_posix() for folder in CSV_DIRS for p in (DATA_DIR / folder).rglob("*.csv")),
        key=lambda path: path.rsplit("/", 1),  # by folder, then by name
    )


def read_csv(path: str) -> Dataset:
    text = (DATA_DIR / path).read_text(encoding="utf-8-sig")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.DictReader(io.StringIO(text, newline=""), dialect=dialect))
    columns = list(rows[0].keys()) if rows else []
    if "parabole" in columns:  # virtual column: language of the parabole ("alem-1243-16" -> Alémanique)
        languages = language_names()
        for row in rows:
            code = "-".join((row["parabole"] or "").split("-")[:2])
            row["parabole.langue"] = languages.get(code, code)
        columns.append("parabole.langue")
    return {"columns": columns, "rows": rows}


def language_names() -> dict[str, str]:
    """{'alem-1243': 'Alémanique', ...} from the <langUsage> of the 1879 TEI
    (a language without a <name> is left out, so it shows its code)."""
    tei = "{http://www.tei-c.org/ns/1.0}"
    return {
        language.get("ident", ""): " ".join(name.split())
        for language in ET.parse(TEI_1879).getroot().iter(tei + "language")
        if (name := language.findtext(tei + "name"))
    }


def list_maps() -> list[AlfMap]:
    maps: list[CartoDialectMap] = read_api("findAllMaps", "maps.json")
    return [
        {
            "id": m["mapId"],
            "number": m["mapIdentifier"],
            "title": m["mapTitle"],
            "context_title": m["contextualizedTitle"],
            "image": m["imageLink"].rsplit("/", 1)[1].removesuffix(".xml"),  # DZI image name
        }
        for m in sorted(maps, key=lambda m: m["mapIndex"])
    ]


def plate_half(maps: list[AlfMap], i: int) -> Literal["left", "right"] | None:
    """Half of the image showing map `maps[i]`, when it is a plate holding two maps side by
    side: CartoDialect then gives the same image to both maps (1903 and 1904), the left
    one being the first."""
    if i + 1 < len(maps) and georef.same_image(read_dzc, maps[i]["image"], maps[i + 1]["image"]):
        return "left"
    if i > 0 and georef.same_image(read_dzc, maps[i - 1]["image"], maps[i]["image"]):
        return "right"
    return None


def map_georef(map_id: str) -> georef.Georef:
    file = CACHE / "georef" / f"{map_id}.json"
    with georef_lock:  # one computation at a time
        if not file.exists():
            maps = list_maps()
            i = next((i for i, m in enumerate(maps) if m["id"] == map_id), None)
            if i is None:
                raise ValueError(f"carte inconnue : {map_id}")
            print(f"calage de la carte {map_id}...", flush=True)
            half = plate_half(maps, i)
            if half:
                print(f"  (planche de deux cartes, celle-ci à {'gauche' if half == 'left' else 'droite'})", flush=True)
            result = georef.georeference(
                map_id,
                maps[i]["image"],
                read_dzc,
                read_api("findAllSurveyPoints", "survey_points.json"),
                read_api(f"findAllInventoryEntriesForD3?mapId={georef.REFERENCE_MAP}",
                         f"positions_{georef.REFERENCE_MAP}.json"),
                half,
            )
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps(result, indent=1))
            print(f"  -> {result['matched_blocks']} blocs appariés, erreur médiane {result['median_error']:.4f}", flush=True)
    result = json.loads(file.read_text())
    result.setdefault("x_range", [0.0, 1.0])  # (files cached before x_range lack it)
    return result


class Handler(SimpleHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlparse(self.path)
        p, q = url.path, parse_qs(url.query)
        try:
            if p == "/api/datasets":
                return self.send_json(list_csv())
            if p == "/api/dataset":
                path = q.get("path", [""])[0]
                if path not in list_csv():
                    return self.send_error(404)
                return self.send_json(read_csv(path))
            if p == "/api/maps":
                return self.send_json(list_maps())
            if p.startswith("/api/georef/"):
                map_id = p.rsplit("/", 1)[1]
                if not map_id.isalnum():
                    return self.send_error(400)
                return self.send_json(map_georef(map_id))
            if p.startswith("/dzc/"):
                path = p[len("/dzc/"):]
                # relative path only: CACHE / "/etc/passwd" would be /etc/passwd
                if ".." in path or not re.fullmatch(r"[\w.-]+(/[\w.-]+)*", path):
                    return self.send_error(400)
                content_type = "application/xml" if path.endswith(".xml") else "image/jpeg"
                return self.send_bytes(read_dzc(path), content_type, cache=True)
        except Exception as e:  # noqa: BLE001 - send the error back to the interface
            print(f"erreur sur {self.path} : {e!r}", file=sys.stderr)
            return self.send_json({"error": str(e)}, code=500)
        return super().do_GET()  # files from static/

    def send_json(self, obj: object, code: int = 200) -> None:
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json", code=code)

    def send_bytes(self, data: bytes, content_type: str, code: int = 200, cache: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if cache:
            self.send_header("Cache-Control", "max-age=31536000")
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self) -> None:
        if not self.path.startswith(("/api/", "/dzc/")):  # files of static/: always check for a newer version
            self.send_header("Cache-Control", "no-cache")  # (Cloudflare kept app.js 4 h otherwise)
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        pass  # quiet (tiles make a lot of requests)


if __name__ == "__main__":
    port = next((int(a) for a in sys.argv[1:] if a.isdigit()), 8000)
    host = next((a.removeprefix("--host=") for a in sys.argv[1:] if a.startswith("--host=")), "0.0.0.0")
    server = ThreadingHTTPServer((host, port), partial(Handler, directory=str(HERE / "static")))
    url = f"http://localhost:{port}"
    print(f"Carte interactive : {url}  (Ctrl+C pour arrêter)")
    if "--no-open" not in sys.argv:
        webbrowser.open(url)
    server.serve_forever()

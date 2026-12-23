"""Űr- és katasztrófafigyelő: nyilvános forrásokat néz, kiemelt eseménynél ntfy értesítést küld."""
import json, math, os, re, sys, time, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

BP = ZoneInfo("Europe/Budapest")
UTC = timezone.utc
ALLAPOT = "allapot.json"
LD_KM = 384400
# Budapest és Pest térsége (NUTS2 kódok)
SAJAT_TERSEG = {"HU10", "HU11", "HU12"}


def le(url):
    req = urllib.request.Request(url, headers={"User-Agent": "urfigyelo/1.0"})
    # átmeneti kiesésnél még kétszer próbálkozik, mielőtt hibát jelez
    for proba in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                adat = r.read()
            break
        except Exception:
            if proba == 2:
                raise
            time.sleep(10 * (proba + 1))
    return json.loads(adat) if adat.strip() else {}


def ido(dt):
    return dt.astimezone(BP).strftime("%Y.%m.%d %H:%M")


def iso(s):
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def tav_bp(lat, lon):
    a, b, c, d = map(math.radians, (47.5, 19.05, lat, lon))
    h = math.sin((c - a) / 2) ** 2 + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def esemeny(kulcs, cim, szoveg, link):
    return {"kulcs": kulcs, "cim": cim, "szoveg": szoveg, "link": link}


def aszteroidak(most, ejjel):
    r = le("https://ssd-api.jpl.nasa.gov/cad.api?date-min=now&date-max=%2B60&dist-max=1LD&sort=date")
    for sor in r.get("data", []):
        s = dict(zip(r["fields"], sor))
        km = float(s["dist"]) * 149597870.7
        h = float(s["h"]) if s.get("h") else 99
        meret = 1329000 / math.sqrt(0.14) * 10 ** (-h / 5)
        t = datetime.strptime(s["cd"], "%Y-%b-%d %H:%M").replace(tzinfo=UTC)
        if not ((km < 40000 and meret >= 20) or meret >= 50):
            continue
        # éjjel csak a 12 órán belüli, a Földet szinte eltaláló test számít
        if ejjel and not (km < 8000 and t - most < timedelta(hours=12)):
            continue
        yield esemeny(f"cad|{s['des']}|{t:%Y%m%d}", f"Közeli aszteroida: {s['des']}",
                      f"{ido(t)}: kb. {meret:.0f} m-es test {km / 1000:.0f} ezer km-re halad el "
                      f"({km / LD_KM:.1f} Hold-távolság). Nem becsapódást jelez, de elég közel és elég nagy ahhoz, hogy figyeljünk rá.",
                      "https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html#/?sstr=" + s["des"].replace(" ", "%20"))


def kockazati_lista(most, ejjel):
    if ejjel:
        return
    for o in le("https://ssd-api.jpl.nasa.gov/sentry.api").get("data", []):
        ts = int(o.get("ts_max") or 0)
        if ts >= 1:
            yield esemeny(f"sentry|{o['des']}|{ts}", f"NASA kockázati lista: Torino-fok {ts}",
                          f"{o.get('fullname', o['des'])}, évek: {o.get('range')}, esély: {float(o['ip']) * 100:.3f}%. "
                          "A csillagászok szerint követni érdemes, de ez még nem biztos becsapódás.",
                          "https://cneos.jpl.nasa.gov/sentry/")


def napvihar(most, ejjel):
    r = le("https://services.swpc.noaa.gov/products/noaa-scales.json")
    hatar = 4 if ejjel else 3
    for k in (["0"] if ejjel else ["0", "1", "2", "3"]):
        e = r.get(k) or {}
        g = int((e.get("G") or {}).get("Scale") or 0)
        if g < hatar:
            continue
        nap = e.get("DateStamp")
        feny = "Magyarországról is látszhat sarki fény." if g >= 4 else "Nálunk sarki fény ritkán, legfeljebb halványan látszik."
        mi = "Zajló" if k == "0" else "Előrejelzett"
        yield esemeny(f"nap|{nap}|{g}", f"{mi} napvihar: G{g}",
                      f"{nap} (NOAA). Zavarhatja a GPS-t, a rádiót és az áramhálózatot. {feny}",
                      "https://www.swpc.noaa.gov/")


def vilag_rengesek(most, ejjel):
    r = le("https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson")
    for f in r.get("features", []):
        p, (lon, lat, mely) = f["properties"], f["geometry"]["coordinates"]
        mag = p.get("mag") or 0
        t = datetime.fromtimestamp(p["time"] / 1000, UTC)
        kozel = tav_bp(lat, lon) <= 300 and mag >= 5
        nagy = mag >= 7 or p.get("alert") == "red"
        if not (kozel or (nagy and not ejjel)) or most - t > timedelta(hours=18):
            continue
        yield esemeny(f"usgs|{f['id']}", f"Földrengés M{mag:.1f}: {p.get('place')}",
                      f"{ido(t)}, mélység {mely:.0f} km, Budapesttől kb. {tav_bp(lat, lon):.0f} km. "
                      "Károkat, áldozatokat okozhat; tenger alatt szökőár is indulhat.", p.get("url"))


def hazai_rengesek(most, ejjel):
    tol = (most - timedelta(hours=18)).strftime("%Y-%m-%dT%H:%M:%S")
    r = le("https://www.seismicportal.eu/fdsnws/event/1/query?format=json&lat=47.5&lon=19.05"
           f"&maxradius=2.7&minmag={5 if ejjel else 4}&limit=10&start={tol}")
    for f in r.get("features", []):
        p = f["properties"]
        if float(p["mag"]) < (5 if ejjel else 4):
            continue
        yield esemeny(f"emsc|{p['unid']}", f"Rengés a környékünkön: M{float(p['mag']):.1f}",
                      f"{ido(iso(p['time']))}, {p.get('flynn_region')}, mélység {float(p.get('depth') or 0):.0f} km, "
                      f"Budapesttől kb. {tav_bp(float(p['lat']), float(p['lon'])):.0f} km.",
                      "https://www.seismicportal.eu/eventdetails.html?unid=" + p["unid"])


def katasztrofak(most, ejjel):
    nevek = {"TC": "Trópusi ciklon", "FL": "Árvíz", "VO": "Vulkánkitörés", "DR": "Aszály", "WF": "Erdőtűz", "EQ": "Földrengés"}
    r = le("https://www.gdacs.org/gdacsapi/api/events/geteventlist/EVENTS4APP")
    for f in r.get("features", []):
        p = f["properties"]
        if p.get("alertlevel") != "Red" or str(p.get("iscurrent")).lower() != "true":
            continue
        if most - iso(p["todate"]) > timedelta(days=3):
            continue
        orszagok = [c.get("iso3") for c in p.get("affectedcountries") or []] + re.split(r"\W+", p.get("iso3") or "")
        itthon = "HUN" in orszagok or "Hungary" in (p.get("country") or "")
        if ejjel and not itthon:
            continue
        hol = p.get("country") or p.get("name")
        yield esemeny(f"gdacs|{p['eventtype']}|{p['eventid']}", f"Piros riasztás: {nevek.get(p['eventtype'], p['eventtype'])} - {hol}",
                      f"Kezdete: {ido(iso(p['fromdate']))}. A GDACS legsúlyosabb fokozata. "
                      + ("Magyarországot is érinti!" if itthon else "Magyarországot közvetlenül nem érinti."),
                      (p.get("url") or {}).get("report"))


def idojaras(most, ejjel):
    r = le("https://feeds.meteoalarm.org/api/v1/warnings/feeds-hungary")
    hatar = 4 if ejjel else 3  # 3 = narancs, 4 = piros
    for w in r["warnings"]:
        a = w["alert"]
        if a.get("status") != "Actual" or a.get("msgType") == "Cancel":
            continue
        for i in a.get("info") or []:
            if not str(i.get("language", "")).lower().startswith("hu"):
                continue
            par = {p["valueName"]: p["value"] for p in i.get("parameter") or []}
            fok = int(par.get("awareness_level", "0").split(";")[0])
            kodok = {g.get("value") for t in i.get("area") or [] for g in t.get("geocode") or []}
            if fok < hatar or not kodok & SAJAT_TERSEG or not i.get("expires"):
                continue
            kezd, veg = iso(i.get("onset") or i["effective"]), iso(i["expires"])
            if veg <= most or kezd - most > timedelta(hours=24):
                continue
            szin = "piros" if fok >= 4 else "narancs"
            fajta = par.get("awareness_type", "").split(";")[0]
            hol = ", ".join(t.get("areaDesc", "") for t in i["area"])
            yield esemeny(f"met|{fajta}|{fok}|{kezd.astimezone(BP):%Y%m%d}|{hol}",
                          f"Időjárás ({szin}): {i.get('event')}",
                          f"{hol}, {ido(kezd)} - {ido(veg)}. {i.get('description') or ''}".strip()[:600],
                          "https://www.met.hu/idojaras/veszelyjelzes/")


FORRASOK = [aszteroidak, kockazati_lista, napvihar, vilag_rengesek, hazai_rengesek, katasztrofak, idojaras]


def kuld(tema, e):
    test = json.dumps({"topic": tema, "title": e["cim"], "message": e["szoveg"],
                       "click": e.get("link") or "", "priority": 3}).encode()
    req = urllib.request.Request("https://ntfy.sh/", data=test, headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30).read()


def fut(most, tema, allapot, kuldo=kuld):
    helyi = most.astimezone(BP)
    ejjel = helyi.hour >= 21 or helyi.hour < 7
    latott = allapot.setdefault("latott", {})
    hibak, okok = [], {}
    for forras in FORRASOK:
        try:
            for e in list(forras(most, ejjel)):
                if e["kulcs"] not in latott:
                    kuldo(tema, e)
                    latott[e["kulcs"]] = most.isoformat()
        except Exception as ex:
            hibak.append(forras.__name__)
            okok[forras.__name__] = f"{type(ex).__name__}: {ex}"[:150]
            print(f"HIBA {forras.__name__}: {ex}", file=sys.stderr)
    # ha egy forrás kiesik, naponta egyszer szól, hogy ne tűnjön nyugalomnak
    nap = f"{helyi:%Y-%m-%d}"
    if hibak and not ejjel and allapot.get("hiba_nap") != nap:
        kuldo(tema, {"cim": "Figyelő: hiányos ellenőrzés", "szoveg": "Nem sikerült lekérni: " + "; ".join(f"{n} ({okok[n]})" for n in hibak), "link": ""})
        allapot["hiba_nap"] = nap
    # régi bejegyzések törlése; a heti bélyeg miatt a tárhely sem marad tevékenység nélkül
    for k, v in list(latott.items()):
        if most - iso(v) > timedelta(days=120):
            del latott[k]
    allapot["het"] = f"{helyi:%G-%V}"
    return hibak


def main():
    tema = os.environ.get("NTFY_TOPIC", "").strip()
    if not tema:
        sys.exit("Hiányzik az NTFY_TOPIC titok (Settings > Secrets and variables > Actions).")
    if os.environ.get("PROBA") == "true":
        kuld(tema, {"cim": "PRÓBA - nincs veszély", "szoveg": "Az űr- és katasztrófafigyelő értesítései működnek.", "link": ""})
        return
    try:
        with open(ALLAPOT, encoding="utf-8") as f:
            allapot = json.load(f)
    except FileNotFoundError:
        allapot = {}
    hibak = fut(datetime.now(UTC), tema, allapot)
    with open(ALLAPOT, "w", encoding="utf-8") as f:
        json.dump(allapot, f, ensure_ascii=False, indent=1, sort_keys=True)
    if len(hibak) == len(FORRASOK):
        sys.exit("Egyik forrás sem érhető el.")


if __name__ == "__main__":
    main()

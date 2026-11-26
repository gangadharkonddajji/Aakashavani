from flask import Flask, render_template, request, jsonify
import urllib.request
import urllib.parse
import json
import time

app = Flask(__name__)

HEADERS = {"User-Agent": "AtmosphereWeatherApp/2.0 (contact@example.com)"}
_CACHE = {}


def cache_get(key):
    item = _CACHE.get(key)
    if not item:
        return None
    expires_at, value = item
    if time.time() > expires_at:
        _CACHE.pop(key, None)
        return None
    return value


def cache_set(key, value, ttl=300):
    _CACHE[key] = (time.time() + ttl, value)


def fetch_json(url: str, timeout: int = 2.5):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def score_place(item: dict, query_lower: str) -> float:
    score = 0.0
    country = (item.get("country") or "").lower()
    country_code = (item.get("country_code") or "").lower()
    admin1 = (item.get("admin1") or "").lower()
    name = (item.get("name") or "").lower()
    feature_code = (item.get("feature_code") or "").upper()
    population = item.get("population") or 0

    # Strongly prioritize India and Karnataka unless user explicitly names another country
    if country == "india" or country_code == "in":
        score += 150.0
    elif country and country not in query_lower:
        score -= 160.0

    if "karnataka" in admin1:
        score += 65.0

    # Exact or prefix name match
    if name == query_lower:
        score += 40.0
    elif name.startswith(query_lower):
        score += 20.0

    # Favor recognized cities/towns/administrative hubs over tiny villages/hamlets
    if feature_code in {"PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"}:
        score += 35.0
    elif feature_code in {"PPL", "PPLT"}:
        score += 15.0
    elif feature_code in {"PPLX", "PPLQ", "STLMT", "FARM"}:
        score -= 25.0

    # Population boost so major places win over minor villages with the same name
    if population > 0:
        score += min(population / 25000.0, 60.0)

    return score


def format_place(item: dict, fallback_query: str):
    name = item.get("name") or fallback_query.title()
    admin2 = item.get("admin2") or ""
    admin1 = item.get("admin1") or ""
    country = item.get("country") or ""

    parts = [name]
    if admin2 and admin2.lower() != name.lower():
        parts.append(admin2)
    if admin1 and admin1.lower() not in [p.lower() for p in parts]:
        parts.append(admin1)
    if country and country.lower() not in [p.lower() for p in parts]:
        parts.append(country)

    short_region = ", ".join([p for p in [name, admin1 or admin2] if p])
    return {
        "name": name,
        "display_name": ", ".join(parts),
        "region_label": short_region,
        "lat": item.get("latitude"),
        "lon": item.get("longitude"),
    }


def search_geocoding_candidates(query: str, count: int = 10):
    q = (query or "").strip()
    if not q:
        return []

    cache_key = f"candidates:{q.lower()}:{count}"
    cached = cache_get(cache_key)
    if cached is not None:
        return cached

    # If user typed e.g. "india kashi", also try cleaning trailing/leading country word for broader matching
    cleaned = q.lower()
    for token in ["india", "karnataka"]:
        cleaned = cleaned.replace(token, "").strip()

    queries_to_try = [q]
    if cleaned and len(cleaned) >= 2 and cleaned != q.lower():
        queries_to_try.append(cleaned)

    merged = []
    seen = set()

    for term in queries_to_try:
        url = (
            f"https://geocoding-api.open-meteo.com/v1/search"
            f"?name={urllib.parse.quote(term)}&count={count}&language=en&format=json"
        )
        try:
            data = fetch_json(url, timeout=2.5)
            for item in data.get("results") or []:
                key = (
                    (item.get("name") or "").lower(),
                    (item.get("admin1") or "").lower(),
                    (item.get("country") or "").lower(),
                    round(item.get("latitude") or 0, 2),
                    round(item.get("longitude") or 0, 2),
                )
                if key not in seen:
                    seen.add(key)
                    merged.append(item)
        except Exception:
            continue

    merged.sort(key=lambda r: score_place(r, q.lower()), reverse=True)
    cache_set(cache_key, merged, ttl=600)
    return merged


def geocode_place(query: str):
    q = (query or "").strip() or "Bengaluru"
    cache_key = f"geo:{q.lower()}"
    cached = cache_get(cache_key)
    if cached:
        return cached

    candidates = search_geocoding_candidates(q, count=10)
    if candidates:
        place = format_place(candidates[0], q)
        cache_set(cache_key, place, ttl=600)
        return place

    return {
        "name": q.title(),
        "display_name": f"{q.title()}, India",
        "region_label": q.title(),
        "lat": 12.9716,
        "lon": 77.5946,
    }


def find_nearby_landmark(lat: float, lon: float, fallback_name: str):
    cache_key = f"lm:{round(lat, 2)}:{round(lon, 2)}:{fallback_name.lower()}"
    cached = cache_get(cache_key)
    if cached:
        return cached

    overpass_query = f"""
    [out:json][timeout:2];
    (
      nwr["tourism"="attraction"]["name"](around:10000,{lat},{lon});
      nwr["historic"]["name"](around:10000,{lat},{lon});
    );
    out center 4;
    """
    url = "https://overpass-api.de/api/interpreter?data=" + urllib.parse.quote(overpass_query)
    try:
        data = fetch_json(url, timeout=2.2)
        for el in data.get("elements", []):
            tags = el.get("tags", {})
            landmark = tags.get("name:en") or tags.get("name")
            if landmark and len(landmark.strip()) > 2:
                result = landmark.strip()
                cache_set(cache_key, result, ttl=900)
                return result
    except Exception:
        pass

    cache_set(cache_key, fallback_name, ttl=300)
    return fallback_name


def fetch_landmark_images(landmark_name: str, city_name: str):
    cache_key = f"imgs:{landmark_name.lower()}:{city_name.lower()}"
    cached = cache_get(cache_key)
    if cached:
        return cached

    terms = []
    for t in [f"{landmark_name} {city_name}", f"{city_name} India", landmark_name, city_name]:
        t = (t or "").strip()
        if t and t.lower() not in [x.lower() for x in terms]:
            terms.append(t)

    urls = []
    for term in terms[:3]:
        wiki_url = (
            "https://en.wikipedia.org/w/api.php"
            f"?action=query&generator=search&gsrsearch={urllib.parse.quote(term)}"
            "&gsrlimit=2&prop=pageimages&pithumbsize=1400&format=json"
        )
        try:
            data = fetch_json(wiki_url, timeout=2.2)
            pages = data.get("query", {}).get("pages", {})
            for _, page in pages.items():
                thumb = page.get("thumbnail", {})
                src = thumb.get("source")
                w = thumb.get("width", 0)
                h = thumb.get("height", 0)
                if src and w >= 500 and w >= h * 0.85 and src not in urls:
                    urls.append(src)
            if len(urls) >= 2:
                break
        except Exception:
            continue

    cache_set(cache_key, urls, ttl=900)
    return urls


def weather_code_to_info(code: int):
    if code in [61, 63, 65, 80, 81, 82, 51, 53, 55, 95, 96, 99]:
        return ("Rainy", "rain", "🌧️")
    if code in [0, 1]:
        return ("Sunny & Clear", "sunny", "☀️")
    if code in [2, 3, 45, 48]:
        return ("Partly Cloudy", "sunny", "⛅")
    return ("Clear Sky", "sunny", "☀️")


def fetch_weather(lat: float, lon: float):
    cache_key = f"wx:{round(lat, 2)}:{round(lon, 2)}"
    cached = cache_get(cache_key)
    if cached:
        return dict(cached)

    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        f"&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
        f"&hourly=temperature_2m,relative_humidity_2m,weather_code"
        f"&timezone=auto"
    )
    try:
        data = fetch_json(url, timeout=2.5)
        cur = data.get("current", {})
        condition_text, effect_type, icon = weather_code_to_info(cur.get("weather_code", 0))

        hourly_times = data.get("hourly", {}).get("time", [])[:6]
        hourly_temps = data.get("hourly", {}).get("temperature_2m", [])[:6]
        hourly_hum = data.get("hourly", {}).get("relative_humidity_2m", [])[:6]
        hourly_codes = data.get("hourly", {}).get("weather_code", [])[:6]

        forecast = []
        for t, temp, hum, c in zip(hourly_times, hourly_temps, hourly_hum, hourly_codes):
            cond, _, h_icon = weather_code_to_info(c)
            forecast.append({
                "time": t.split("T")[-1][:5],
                "temp": round(temp),
                "humidity": hum,
                "condition": cond,
                "icon": h_icon,
            })

        result = {
            "temp": round(cur.get("temperature_2m", 25)),
            "feels_like": round(cur.get("apparent_temperature", 26)),
            "humidity": cur.get("relative_humidity_2m", 62),
            "wind": round(cur.get("wind_speed_10m", 11)),
            "condition": condition_text,
            "effect": effect_type,
            "icon": icon,
            "hourly": forecast,
        }
        cache_set(cache_key, result, ttl=300)
        return dict(result)
    except Exception:
        return {
            "temp": 25,
            "feels_like": 26,
            "humidity": 62,
            "wind": 11,
            "condition": "Sunny & Clear",
            "effect": "sunny",
            "icon": "☀️",
            "hourly": [
                {"time": "12:00", "temp": 26, "humidity": 60, "condition": "Sunny & Clear", "icon": "☀️"},
                {"time": "15:00", "temp": 28, "humidity": 55, "condition": "Sunny & Clear", "icon": "☀️"},
                {"time": "18:00", "temp": 25, "humidity": 65, "condition": "Partly Cloudy", "icon": "⛅"},
                {"time": "21:00", "temp": 22, "humidity": 72, "condition": "Clear Sky", "icon": "🌙"},
            ],
        }


@app.route("/api/suggest")
def api_suggest():
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"suggestions": []})

    candidates = search_geocoding_candidates(q, count=7)
    suggestions = []
    for item in candidates[:6]:
        formatted = format_place(item, q)
        suggestions.append({
            "name": formatted["name"],
            "display": formatted["display_name"],
        })

    return jsonify({"suggestions": suggestions})


@app.route("/", methods=["GET", "POST"])
def index():
    return render_template("index.html")


@app.route("/api/weather", methods=["GET", "POST"])
def api_weather():
    if request.method == "POST":
        payload = request.get_json(silent=True) or request.form
        query = payload.get("q", "Bengaluru")
        effect_override = payload.get("effect", "")
    else:
        query = request.args.get("q", "Bengaluru")
        effect_override = request.args.get("effect", "")

    place = geocode_place(query)
    weather = fetch_weather(place["lat"], place["lon"])
    landmark = find_nearby_landmark(place["lat"], place["lon"], place["name"])
    images = fetch_landmark_images(landmark, place["name"])

    if effect_override in ["rain", "sunny"]:
        weather["effect"] = effect_override

    return jsonify({
        "location": {
            "display_name": place["display_name"],
            "region_label": place["region_label"],
            "landmark_caption": f"Nearby landmark: {landmark}",
            "bg_images": images,
        },
        "weather": weather,
    })


if __name__ == "__main__":
    app.run(debug=True, port=5000)
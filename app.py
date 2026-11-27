from datetime import datetime
from flask import Flask, render_template, request, jsonify
import urllib.request
import urllib.parse
import json
import time

app = Flask(__name__)

HEADERS = {
    "User-Agent": "AtmosphereWeatherApp/3.1 (https://github.com/gangadharkonddajji/Aakasha-vani)"
}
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


def fetch_json(url: str, timeout: float = 3.5):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def clean_parts(parts):
    seen = set()
    out = []
    for p in parts:
        if not p:
            continue
        val = str(p).strip()
        key = val.lower()
        if val and key not in seen:
            seen.add(key)
            out.append(val)
    return out


def score_open_meteo_item(item: dict, query_lower: str) -> float:
    score = 0.0
    country = (item.get("country") or "").lower()
    country_code = (item.get("country_code") or "").lower()
    admin1 = (item.get("admin1") or "").lower()
    name = (item.get("name") or "").lower()
    feature_code = (item.get("feature_code") or "").upper()
    population = item.get("population") or 0

    if country == "india" or country_code == "in":
        score += 150.0
    elif country and country not in query_lower:
        score -= 140.0

    if "karnataka" in admin1:
        score += 55.0

    if name == query_lower:
        score += 45.0
    elif name.startswith(query_lower):
        score += 22.0
    elif query_lower in name:
        score += 10.0

    if feature_code in {"PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"}:
        score += 35.0
    elif feature_code in {"PPL", "PPLT"}:
        score += 18.0
    elif feature_code in {"PPLX", "PPLQ", "STLMT", "FARM"}:
        score -= 20.0

    if population > 0:
        score += min(population / 25000.0, 60.0)

    return score


def format_open_meteo_place(item: dict, fallback_query: str):
    name = (item.get("name") or fallback_query.title()).strip()
    admin2 = (item.get("admin2") or "").strip()
    admin1 = (item.get("admin1") or "").strip()
    country = (item.get("country") or "").strip()

    region_parts = clean_parts([admin2, admin1, country])
    if region_parts and region_parts[0].lower() == name.lower():
        region_parts = region_parts[1:]

    display_name = ", ".join(clean_parts([name] + region_parts))
    short_region = ", ".join(clean_parts([admin2, admin1])) or country or name

    return {
        "name": name,
        "display_name": display_name,
        "region_label": short_region,
        "lat": round(float(item["latitude"]), 5),
        "lon": round(float(item["longitude"]), 5),
    }


def search_photon_places(query: str, limit: int = 8):
    results = []
    q = (query or "").strip()
    if not q:
        return results

    url = (
        "https://photon.komoot.io/api/"
        f"?q={urllib.parse.quote(q)}&limit={limit}&lang=en&lat=15.3173&lon=75.7139"
    )
    try:
        data = fetch_json(url, timeout=3.0)
        q_lower = q.lower()
        for feat in data.get("features") or []:
            props = feat.get("properties") or {}
            coords = (feat.get("geometry") or {}).get("coordinates") or []
            if len(coords) < 2:
                continue

            lon, lat = float(coords[0]), float(coords[1])
            name = (props.get("name") or props.get("city") or props.get("locality") or "").strip()
            if not name:
                continue

            locality = (
                props.get("locality")
                or props.get("suburb")
                or props.get("village")
                or props.get("town")
                or props.get("city")
                or ""
            )
            district = props.get("district") or props.get("county") or ""
            state = props.get("state") or ""
            country = props.get("country") or ""
            country_code = (props.get("countrycode") or "").lower()

            region_parts = clean_parts([
                locality if locality.lower() != name.lower() else "",
                district,
                state,
                country,
            ])
            display_name = ", ".join(clean_parts([name] + region_parts))
            short_region = ", ".join(clean_parts([district, state])) or country or name

            score = 80.0
            if country_code == "in" or country.lower() == "india":
                score += 140.0
            elif country and country.lower() not in q_lower:
                score -= 140.0

            if "karnataka" in state.lower():
                score += 55.0

            if name.lower() == q_lower:
                score += 45.0
            elif name.lower().startswith(q_lower):
                score += 22.0
            elif q_lower in name.lower():
                score += 10.0

            results.append({
                "name": name,
                "display_name": display_name,
                "region_label": short_region,
                "lat": round(lat, 5),
                "lon": round(lon, 5),
                "_score": score,
            })
    except Exception:
        pass
    return results


def search_places(query: str, count: int = 8):
    q = (query or "").strip()
    if not q:
        return []

    cache_key = f"places_v3:{q.lower()}:{count}"
    cached = cache_get(cache_key)
    if cached is not None:
        return cached

    q_lower = q.lower()
    cleaned = q_lower
    for token in ["india", "karnataka"]:
        cleaned = cleaned.replace(token, "").strip()

    queries_to_try = [q]
    if cleaned and len(cleaned) >= 2 and cleaned != q_lower:
        queries_to_try.append(cleaned)

    scored_items = []
    for term in queries_to_try:
        url = (
            "https://geocoding-api.open-meteo.com/v1/search"
            f"?name={urllib.parse.quote(term)}&count={count}&language=en&format=json"
        )
        try:
            data = fetch_json(url, timeout=2.8)
            for item in data.get("results") or []:
                if item.get("latitude") is None or item.get("longitude") is None:
                    continue
                fmt = format_open_meteo_place(item, q)
                fmt["_score"] = score_open_meteo_item(item, q_lower)
                scored_items.append(fmt)
        except Exception:
            continue

    scored_items.extend(search_photon_places(q, limit=count))
    scored_items.sort(key=lambda x: x["_score"], reverse=True)

    unique = []
    for cand in scored_items:
        dup = False
        for prev in unique:
            same_coord = abs(cand["lat"] - prev["lat"]) < 0.03 and abs(cand["lon"] - prev["lon"]) < 0.03
            same_label = cand["display_name"].lower() == prev["display_name"].lower()
            if same_label or (same_coord and cand["name"].lower() == prev["name"].lower()):
                dup = True
                break
        if not dup:
            unique.append({
                "name": cand["name"],
                "display_name": cand["display_name"],
                "region_label": cand["region_label"],
                "lat": cand["lat"],
                "lon": cand["lon"],
            })
        if len(unique) >= count:
            break

    cache_set(cache_key, unique, ttl=600)
    return unique


def resolve_place(query: str, lat=None, lon=None, label: str = ""):
    if lat is not None and lon is not None:
        try:
            f_lat = round(float(lat), 5)
            f_lon = round(float(lon), 5)
            disp = (label or query or "Selected Place").strip()
            parts = [p.strip() for p in disp.split(",") if p.strip()]
            name = parts[0] if parts else disp
            region_label = ", ".join(parts[1:3]) if len(parts) > 1 else name
            return {
                "name": name,
                "display_name": disp,
                "region_label": region_label,
                "lat": f_lat,
                "lon": f_lon,
            }
        except ValueError:
            pass

    q = (query or "").strip() or "Bengaluru"
    matches = search_places(q, count=8)
    if matches:
        return matches[0]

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


def build_flirty_line(effect_type: str, temp_c: float, humidity_pct: float) -> str:
    temp = float(temp_c if temp_c is not None else 25)
    humidity = float(humidity_pct if humidity_pct is not None else 55)

    if effect_type == "sunny" and temp >= 30:
        return (
            "Hey gorgeous, put on some sunscreen—the sun isn't the only thing shining too bright today, "
            "and the world needs to keep admiring that cute face 😉☀️✨"
        )
    if effect_type == "rain":
        return (
            "Take an umbrella, cutie—if you catch a cold, that’s a total heartbreak for the whole world "
            "(and especially for the people who adore you) ☔🥺💕"
        )
    if temp <= 20:
        return (
            "It’s getting chilly, handsome/gorgeous—slap on some moisturizer so that skin stays "
            "dangerously soft, because cold weather shouldn't steal your glow ❄️😌✨"
        )
    if temp >= 32:
        return (
            "Is it just the weather heating up, or is it you? Either way, drink some water and stay cool "
            "before you melt hearts—and yourself 🔥😉🥤"
        )
    if humidity >= 78:
        return (
            "Humidity is running high and the air feels sticky, so keep it light, drink water, "
            "and let that smile carry you right through it 💦😌✨"
        )
    if humidity <= 35:
        return (
            "The air is super dry today—keep water close and moisturize up so your glow stays untouched 💧😉🌸"
        )
    if effect_type == "sunny":
        return (
            "Careful out there! Even the sun gets jealous of your glow, so wear sunscreen and keep "
            "making the day look better 😎☀️💫"
        )
    return (
        "Soft skies, cute energy, and a great day ahead—don't forget to take care of yourself "
        "because you look way too good to rush past 😉✨☁️"
    )


def fetch_weather(lat: float, lon: float):
    cache_key = f"wx_v3:{round(lat, 2)}:{round(lon, 2)}"
    cached = cache_get(cache_key)
    if cached:
        return dict(cached)

    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        f"&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
        f"&hourly=temperature_2m,relative_humidity_2m,weather_code"
        f"&timezone=auto"
        f"&forecast_days=2"
    )
    try:
        data = fetch_json(url, timeout=3.0)
        cur = data.get("current", {})
        cur_time_str = cur.get("time", "")

        formatted_date = ""
        current_hour_dt = None
        try:
            dt = datetime.fromisoformat(cur_time_str)
            formatted_date = dt.strftime("%A, %d %b %Y")
            current_hour_dt = dt.replace(minute=0, second=0, microsecond=0)
        except Exception:
            formatted_date = cur_time_str[:10]

        condition_text, effect_type, icon = weather_code_to_info(cur.get("weather_code", 0))
        temp_val = round(cur.get("temperature_2m", 25))
        humidity_val = cur.get("relative_humidity_2m", 62)

        hourly_block = data.get("hourly", {})
        hourly_times = hourly_block.get("time", [])
        hourly_temps = hourly_block.get("temperature_2m", [])
        hourly_hum = hourly_block.get("relative_humidity_2m", [])
        hourly_codes = hourly_block.get("weather_code", [])

        forecast = []
        for t, temp, hum, c in zip(hourly_times, hourly_temps, hourly_hum, hourly_codes):
            try:
                slot_dt = datetime.fromisoformat(t)
            except Exception:
                continue

            if current_hour_dt and slot_dt < current_hour_dt:
                continue

            cond, _, h_icon = weather_code_to_info(c)
            is_now = current_hour_dt is not None and slot_dt == current_hour_dt
            forecast.append({
                "time": "Now" if is_now else slot_dt.strftime("%H:%M"),
                "temp": round(temp),
                "humidity": hum,
                "condition": cond,
                "icon": h_icon,
            })
            if len(forecast) >= 5:
                break

        result = {
            "date": formatted_date,
            "temp": temp_val,
            "feels_like": round(cur.get("apparent_temperature", 26)),
            "humidity": humidity_val,
            "wind": round(cur.get("wind_speed_10m", 11)),
            "condition": condition_text,
            "effect": effect_type,
            "icon": icon,
            "flirty_line": build_flirty_line(effect_type, temp_val, humidity_val),
            "hourly": forecast,
        }
        cache_set(cache_key, result, ttl=300)
        return dict(result)
    except Exception:
        fallback_date = datetime.now().strftime("%A, %d %b %Y")
        return {
            "date": fallback_date,
            "temp": 25,
            "feels_like": 26,
            "humidity": 62,
            "wind": 11,
            "condition": "Sunny & Clear",
            "effect": "sunny",
            "icon": "☀️",
            "flirty_line": build_flirty_line("sunny", 25, 62),
            "hourly": [
                {"time": "Now", "temp": 25, "humidity": 62, "condition": "Sunny & Clear", "icon": "☀️"},
                {"time": "13:00", "temp": 26, "humidity": 60, "condition": "Sunny & Clear", "icon": "☀️"},
                {"time": "14:00", "temp": 27, "humidity": 58, "condition": "Sunny & Clear", "icon": "☀️"},
                {"time": "15:00", "temp": 28, "humidity": 55, "condition": "Partly Cloudy", "icon": "⛅"},
                {"time": "16:00", "temp": 26, "humidity": 59, "condition": "Partly Cloudy", "icon": "⛅"},
            ],
        }


@app.route("/api/suggest")
def api_suggest():
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"suggestions": []})

    candidates = search_places(q, count=6)
    suggestions = [
        {
            "name": item["name"],
            "display": item["display_name"],
            "lat": item["lat"],
            "lon": item["lon"],
        }
        for item in candidates
    ]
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
        lat_param = payload.get("lat")
        lon_param = payload.get("lon")
        label_param = payload.get("label", "")
    else:
        query = request.args.get("q", "Bengaluru")
        effect_override = request.args.get("effect", "")
        lat_param = request.args.get("lat")
        lon_param = request.args.get("lon")
        label_param = request.args.get("label", "")

    place = resolve_place(query, lat=lat_param, lon=lon_param, label=label_param)
    weather = fetch_weather(place["lat"], place["lon"])
    landmark = find_nearby_landmark(place["lat"], place["lon"], place["name"])
    images = fetch_landmark_images(landmark, place["name"])

    if effect_override in ["rain", "sunny"]:
        weather["effect"] = effect_override
        weather["flirty_line"] = build_flirty_line(
            effect_override, weather["temp"], weather["humidity"]
        )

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
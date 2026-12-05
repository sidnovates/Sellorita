"""Real-world inputs for the NewsTrendAgent: today's weather and local headlines.

* Weather: Open-Meteo (free, no API key). City name -> coordinates via its geocoding
  API, then today's forecast. WMO weather codes are turned into words.
* Headlines: NewsAPI.org, only if NEWS_API_KEY is set; otherwise there are none.

These are plain functions returning plain data, so tests replace them with
monkeypatch and the agent's logic is tested without the network.
"""

from __future__ import annotations

from datetime import date, timedelta

import httpx

from common.settings import get_settings

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
NEWS_URL = "https://newsapi.org/v2/everything"
TIMEOUT_SECONDS = 10.0

# WMO weather interpretation codes, as used by Open-Meteo.
WMO_CODES = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 71: "light snow", 73: "snow",
    75: "heavy snow", 80: "rain showers", 81: "rain showers", 82: "heavy rain showers",
    95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail",
}  # fmt: skip


def fetch_weather(city: str) -> str:
    """E.g. 'light rain, 22-28°C, 70% chance of rain'. Raises on any failure."""
    with httpx.Client(timeout=TIMEOUT_SECONDS) as http:
        geo = http.get(GEOCODE_URL, params={"name": city, "count": 1})
        geo.raise_for_status()
        places = geo.json().get("results") or []
        if not places:
            raise LookupError(f"city not found: {city}")
        forecast = http.get(
            FORECAST_URL,
            params={
                "latitude": places[0]["latitude"],
                "longitude": places[0]["longitude"],
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                "precipitation_probability_max",
                "timezone": "auto",
                "forecast_days": 1,
            },
        )
        forecast.raise_for_status()
    daily = forecast.json()["daily"]
    sky = WMO_CODES.get(daily["weather_code"][0], "mixed weather")
    low, high = round(daily["temperature_2m_min"][0]), round(daily["temperature_2m_max"][0])
    rain = daily.get("precipitation_probability_max", [None])[0]
    text = f"{sky}, {low}-{high}°C"
    return f"{text}, {rain}% chance of rain" if rain else text


def fetch_headlines(city: str, day: date, limit: int = 8) -> list[str]:
    """Recent English headlines mentioning the city; [] without NEWS_API_KEY."""
    key = get_settings().news_api_key.get_secret_value()
    if not key:
        return []
    response = httpx.get(
        NEWS_URL,
        params={
            "q": f'"{city}"',
            "language": "en",
            "sortBy": "publishedAt",
            "from": (day - timedelta(days=2)).isoformat(),
            "pageSize": limit,
        },
        headers={"X-Api-Key": key},  # header, not query string: keeps the key out of logs
        timeout=TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return [a["title"] for a in response.json().get("articles", []) if a.get("title")]

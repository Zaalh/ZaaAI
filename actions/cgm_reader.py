from __future__ import annotations

import json
import os
import re
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, pstdev
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

try:
    import requests
except Exception:
    requests = None


# Draagbare defaults. Persoonlijke Tailscale- en LAN-adressen horen in de
# genegeerde config/cgm.json of in CGM_BASE_URLS (komma-gescheiden).
DEFAULT_CGM_URLS = (
    "http://zaamacserver:1337/",
    "http://zaamacserver.local:1337/",
)
CGM_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "cgm.json"
PROBE_TIMEOUT = 1.5
MMOL_PER_MGDL = 1 / 18.0182

_resolved_default_url: str | None = None


TREND_ARROWS = {
    "DoubleUp": "↑↑",
    "SingleUp": "↑",
    "FortyFiveUp": "↗",
    "Flat": "→",
    "FortyFiveDown": "↘",
    "SingleDown": "↓",
    "DoubleDown": "↓↓",
    "NOT COMPUTABLE": "?",
    "RATE OUT OF RANGE": "?",
}


def _log(message: str, player=None) -> None:
    print(f"[CGM] {message}")
    if player:
        try:
            player.write_log(f"[CGM] {message}")
        except Exception:
            pass


def _port_is_open(url: str, timeout: float) -> bool:
    parts = urlsplit(url)
    host = parts.hostname
    if not host:
        return False
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except OSError:
        return False


def _clean_base_url(url: str) -> str:
    raw = url.strip()
    if not raw.startswith(("http://", "https://")):
        raw = "http://" + raw
    return raw.rstrip("/") + "/"


def _configured_default_urls() -> list[str]:
    """Load private endpoints without committing them to the repository."""
    configured: list[str] = []
    env_value = os.environ.get("CGM_BASE_URLS", "")
    if env_value:
        configured.extend(part for part in env_value.split(",") if part.strip())

    try:
        payload = json.loads(CGM_CONFIG_PATH.read_text(encoding="utf-8"))
        value = payload.get("base_urls", []) if isinstance(payload, dict) else []
        if isinstance(value, str):
            configured.append(value)
        elif isinstance(value, list):
            configured.extend(item for item in value if isinstance(item, str))
    except (OSError, ValueError):
        pass

    urls: list[str] = []
    for raw in (*configured, *DEFAULT_CGM_URLS):
        if not raw.strip():
            continue
        url = _clean_base_url(raw)
        if url not in urls:
            urls.append(url)
    return urls


def _candidate_base_urls(explicit_url: str | None) -> list[str]:
    if explicit_url:
        return [_clean_base_url(explicit_url)]

    urls = _configured_default_urls()
    if _resolved_default_url in urls:
        urls.remove(_resolved_default_url)
        urls.insert(0, _resolved_default_url)
    return urls


def _http_get(session: Any, url: str, timeout: float, accept: str | None = None) -> str:
    if requests is not None and session is not None:
        headers = {"Accept": accept} if accept else None
        response = session.get(url, timeout=timeout, headers=headers)
        response.raise_for_status()
        return response.text

    headers = {"Accept": accept} if accept else {}
    request = Request(url, headers=headers)
    with urlopen(request, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, errors="replace")


def _fetch_json(session: Any, url: str, timeout: float) -> Any:
    text = _http_get(session, url, timeout, accept="application/json").strip()
    if not text:
        raise ValueError("empty response")
    return json.loads(text)


def _fetch_text(session: Any, url: str, timeout: float) -> str:
    return _http_get(session, url, timeout)


def _first_entry(payload: Any) -> dict[str, Any] | None:
    if isinstance(payload, list):
        rows = [row for row in payload if isinstance(row, dict)]
        return rows[0] if rows else None
    if isinstance(payload, dict):
        for key in ("entries", "sgv", "data", "readings"):
            value = payload.get(key)
            if isinstance(value, list):
                rows = [row for row in value if isinstance(row, dict)]
                if rows:
                    return rows[0]
        return payload
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r"-?\d+(?:[.,]\d+)?", value)
        if match:
            return float(match.group(0).replace(",", "."))
    return None


def _extract_glucose(entry: dict[str, Any]) -> tuple[float | None, str | None]:
    for key in ("mmol", "mmol_l", "mmolL", "glucoseMmol", "glucose_mmol"):
        value = _number(entry.get(key))
        if value is not None:
            return value, "mmol/L"

    for key in ("sgv", "mgdl", "mg_dL", "mg/dL", "glucose", "value", "reading"):
        value = _number(entry.get(key))
        if value is None:
            continue
        if value > 40:
            return value * MMOL_PER_MGDL, "mg/dL"
        return value, "mmol/L"

    return None, None


def _extract_delta(entry: dict[str, Any], source_unit: str | None) -> float | None:
    for key in ("delta", "glucoseDelta", "change", "slope"):
        value = _number(entry.get(key))
        if value is None:
            continue
        if source_unit == "mg/dL" and abs(value) > 1.5:
            return value * MMOL_PER_MGDL
        return value
    return None


def _extract_timestamp(entry: dict[str, Any]) -> tuple[datetime | None, str | None]:
    for key in ("dateString", "sysTime", "displayTime", "timestamp", "time"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            raw = value.strip()
            try:
                iso = raw.replace("Z", "+00:00")
                return datetime.fromisoformat(iso), raw
            except Exception:
                return None, raw

    for key in ("date", "mills", "created_at_ms"):
        value = _number(entry.get(key))
        if value is None:
            continue
        if value > 10_000_000_000:
            value = value / 1000
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc), None
        except Exception:
            pass

    return None, None


def _age_minutes(measured_at: datetime | None) -> int | None:
    if measured_at is None:
        return None
    now = datetime.now(measured_at.tzinfo or timezone.utc)
    return max(0, int((now - measured_at).total_seconds() // 60))


def _classify(mmol: float | None) -> str:
    if mmol is None:
        return "onbekend"
    if mmol < 3.0:
        return "ernstig laag"
    if mmol < 3.9:
        return "laag"
    if mmol <= 10.0:
        return "binnen gebruikelijke range"
    if mmol <= 13.9:
        return "hoog"
    return "zeer hoog"


def _find_embedded_entry(html: str) -> dict[str, Any] | None:
    patterns = [
        r'"sgv"\s*:\s*\d+[^{}]{0,500}',
        r'"glucose"\s*:\s*"?\d+(?:[.,]\d+)?"?[^{}]{0,500}',
        r'"mmol"\s*:\s*"?\d+(?:[.,]\d+)?"?[^{}]{0,500}',
    ]
    for pattern in patterns:
        match = re.search(pattern, html, re.IGNORECASE)
        if not match:
            continue
        start = html.rfind("{", 0, match.start())
        end = html.find("}", match.end())
        if start >= 0 and end > start:
            try:
                parsed = json.loads(html[start : end + 1])
            except Exception:
                continue
            if isinstance(parsed, dict):
                return parsed

    text_match = re.search(r"(\d{2,3}(?:[.,]\d)?)\s*(?:mmol|mg/dl|mg/dL)", html)
    if text_match:
        raw = text_match.group(0)
        value = _number(raw)
        if value is not None:
            return {"glucose": value, "raw": raw}
    return None


def _format_result(source: str, kind: str, entry: dict[str, Any]) -> str:
    mmol, source_unit = _extract_glucose(entry)
    delta = _extract_delta(entry, source_unit)
    measured_at, raw_time = _extract_timestamp(entry)
    age = _age_minutes(measured_at)
    direction = str(entry.get("direction") or entry.get("trend") or "").strip()
    arrow = TREND_ARROWS.get(direction, direction or "")
    status = _classify(mmol)

    lines = [f"CGM bron: {kind} ({source})"]
    if mmol is None:
        lines.append("Ik kon geen duidelijke glucosewaarde vinden in de respons.")
    else:
        mgdl = mmol / MMOL_PER_MGDL
        lines.append(f"Huidige glucose: {mmol:.1f} mmol/L ({mgdl:.0f} mg/dL).")
        lines.append(f"Status: {status}.")
    if delta is not None:
        lines.append(f"Verandering: {delta:+.1f} mmol/L.")
    if arrow:
        lines.append(f"Trend: {arrow}.")
    if age is not None:
        lines.append(f"Meting is ongeveer {age} minuten oud.")
    elif raw_time:
        lines.append(f"Tijdstempel: {raw_time}.")
    lines.append("Medische beslissingen altijd controleren met je CGM-app of meetapparaat.")
    return " ".join(lines)


def _entry_to_point(entry: dict[str, Any]) -> dict[str, Any] | None:
    mmol, source_unit = _extract_glucose(entry)
    if mmol is None:
        return None
    measured_at, _ = _extract_timestamp(entry)
    direction = str(entry.get("direction") or entry.get("trend") or "").strip()
    delta = _extract_delta(entry, source_unit)
    return {
        "mmol": mmol,
        "mgdl": mmol / MMOL_PER_MGDL,
        "measured_at": measured_at,
        "direction": direction,
        "delta": delta,
    }


def _extract_entries(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("entries", "sgv", "data", "readings"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
        return [payload]
    return []


def _fetch_history(
    session: Any,
    base_url: str,
    timeout: float,
    count: int,
) -> tuple[str, list[dict[str, Any]]]:
    candidates = [
        ("Nightscout SGV history", f"api/v1/entries/sgv.json?count={count}"),
        ("Nightscout entries history", f"api/v1/entries.json?count={count}"),
    ]
    errors: list[str] = []
    for kind, path in candidates:
        url = urljoin(base_url, path)
        try:
            payload = _fetch_json(session, url, timeout)
            entries = _extract_entries(payload)
            if entries:
                return f"{kind} ({url})", entries
        except Exception as exc:
            errors.append(f"{path}: {exc}")
    raise RuntimeError(errors[-1] if errors else "geen historische CGM-data gevonden")


def _longest_run(points: list[dict[str, Any]], predicate) -> int:
    longest = current = 0
    for point in points:
        if predicate(point["mmol"]):
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return longest


def _time_bucket(dt: datetime | None) -> str:
    if dt is None:
        return "onbekend"
    local = dt.astimezone()
    hour = local.hour
    if 5 <= hour < 11:
        return "ochtend"
    if 11 <= hour < 17:
        return "middag"
    if 17 <= hour < 23:
        return "avond"
    return "nacht"


def _format_history_analysis(source: str, entries: list[dict[str, Any]], hours: float) -> str:
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    points = []
    for entry in entries:
        point = _entry_to_point(entry)
        if not point:
            continue
        measured_at = point["measured_at"]
        if measured_at is not None:
            comparable = measured_at.astimezone(timezone.utc) if measured_at.tzinfo else measured_at.replace(tzinfo=timezone.utc)
            if comparable < since:
                continue
        points.append(point)

    if not points:
        return f"Ik kon geen bruikbare CGM-punten vinden voor de laatste {hours:g} uur."

    dated = [p for p in points if p["measured_at"] is not None]
    if dated:
        dated.sort(key=lambda p: p["measured_at"], reverse=True)
        points = dated + [p for p in points if p["measured_at"] is None]

    values = [p["mmol"] for p in points]
    low = sum(1 for v in values if v < 3.9)
    in_range = sum(1 for v in values if 3.9 <= v <= 10.0)
    high = sum(1 for v in values if v > 10.0)
    total = len(values)
    avg = mean(values)
    variability = pstdev(values) if total > 1 else 0.0
    minimum = min(points, key=lambda p: p["mmol"])
    maximum = max(points, key=lambda p: p["mmol"])
    latest = points[0]
    oldest = points[-1]
    net_change = latest["mmol"] - oldest["mmol"]
    longest_low = _longest_run(list(reversed(points)), lambda v: v < 3.9)
    longest_high = _longest_run(list(reversed(points)), lambda v: v > 10.0)

    bucket_totals: dict[str, list[float]] = {}
    for point in points:
        bucket_totals.setdefault(_time_bucket(point["measured_at"]), []).append(point["mmol"])
    bucket_summary = ", ".join(
        f"{bucket}: {mean(vals):.1f}"
        for bucket, vals in sorted(bucket_totals.items())
        if bucket != "onbekend"
    )

    trend_words = []
    if net_change >= 1.5:
        trend_words.append("netto stijgend")
    elif net_change <= -1.5:
        trend_words.append("netto dalend")
    else:
        trend_words.append("netto stabiel")
    if variability >= 2.5:
        trend_words.append("hoge variabiliteit")
    elif variability <= 0.8:
        trend_words.append("lage variabiliteit")

    lines = [
        f"CGM analysebron: {source}.",
        f"Periode: laatste {hours:g} uur, {total} metingen.",
        f"Gemiddelde: {avg:.1f} mmol/L; laagste: {minimum['mmol']:.1f}; hoogste: {maximum['mmol']:.1f}; variabiliteit: {variability:.1f}.",
        f"Time in range 3.9-10.0: {in_range / total * 100:.0f}%; laag: {low / total * 100:.0f}%; hoog: {high / total * 100:.0f}%.",
        f"Patroon: {', '.join(trend_words)}; netto verandering {net_change:+.1f} mmol/L.",
    ]
    if longest_low:
        lines.append(f"Langste lage reeks: ongeveer {longest_low} metingen.")
    if longest_high:
        lines.append(f"Langste hoge reeks: ongeveer {longest_high} metingen.")
    if bucket_summary:
        lines.append(f"Gemiddelde per dagdeel: {bucket_summary}.")
    lines.append("Dit is patroonherkenning, geen medisch advies; verifieer opvallende patronen met je CGM-app of behandelaar.")
    return " ".join(lines)


def cgm_reader(parameters: dict, player=None, session_memory=None) -> str:
    global _resolved_default_url

    params = parameters or {}
    explicit_url = params.get("url") or params.get("base_url")
    base_urls = _candidate_base_urls(explicit_url)
    timeout = float(params.get("timeout") or 5)
    action = str(params.get("action") or "current").strip().lower()
    hours = float(params.get("hours") or 24)
    count = int(params.get("count") or max(48, min(1200, hours * 12 + 24)))

    candidates = [
        ("Nightscout current", "api/v1/entries/current.json"),
        ("Nightscout entries", "api/v1/entries/sgv.json?count=1"),
        ("Nightscout entries", "api/v1/entries.json?count=1"),
        ("xDrip pebble", "pebble"),
        ("xDrip SGV", "sgv.json"),
    ]

    session = requests.Session() if requests is not None else None
    errors: list[str] = []

    for index, base_url in enumerate(base_urls):
        _log(f"Reading {base_url}", player)
        if not _port_is_open(base_url, min(timeout, PROBE_TIMEOUT)):
            errors.append(f"{base_url}: poort niet bereikbaar")
            continue

        if action in {"analyze", "analysis", "patterns", "history", "trend"}:
            try:
                source, entries = _fetch_history(session, base_url, timeout, count)
                if not explicit_url:
                    _resolved_default_url = base_url
                if index:
                    _log(f"Fallback naar {base_url}", player)
                return _format_history_analysis(source, entries, hours)
            except Exception as exc:
                errors.append(f"{base_url}: {exc}")
                continue

        for kind, path in candidates:
            url = urljoin(base_url, path)
            try:
                payload = _fetch_json(session, url, timeout)
                entry = _first_entry(payload)
                if entry and _extract_glucose(entry)[0] is not None:
                    if not explicit_url:
                        _resolved_default_url = base_url
                    if index:
                        _log(f"Fallback naar {base_url}", player)
                    return _format_result(url, kind, entry)
            except Exception as exc:
                errors.append(f"{url}: {exc}")

        try:
            html = _fetch_text(session, base_url, timeout)
            entry = _find_embedded_entry(html)
            if entry and _extract_glucose(entry)[0] is not None:
                if not explicit_url:
                    _resolved_default_url = base_url
                if index:
                    _log(f"Fallback naar {base_url}", player)
                return _format_result(base_url, "HTML fallback", entry)
            errors.append(f"{base_url}: geen CGM-waarde gevonden")
        except Exception as exc:
            errors.append(f"{base_url}: {exc}")

    if not explicit_url:
        _resolved_default_url = None
    tried = ", ".join(base_urls)
    return (
        f"Ik kan de CGM-server niet direct lezen via: {tried}. "
        f"Laatste fout: {errors[-1] if errors else 'onbekend'}. "
        "Controleer of de CGM-pagina open/bereikbaar is op hetzelfde netwerk."
    )

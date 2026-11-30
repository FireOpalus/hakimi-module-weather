"""Authenticated weather controls (in-process & remote plugin), mounted by the host."""

from __future__ import annotations

from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from hakimi.admin_common import body, domain_lock, require_component, service
from hakimi.modules.weather_location import (
    LocationLookupUnavailable,
    WeatherLocation,
    find_cities,
    locate_server,
)
from hakimi.security import Rejected

router = APIRouter()


class WeatherCityQuery(BaseModel):
    """Strict city geocoding lookup input."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    query: str = Field(min_length=2, max_length=80)


def _weather_module(svc: Any) -> Any:
    registry = getattr(svc, "modules", None)
    if registry is not None:
        return registry.get("weather")
    return getattr(svc, "weather", None)


def _raise_weather_rpc_http_error(exc: Rejected) -> NoReturn:
    code = str(exc)
    if code in {
        "invalid_admin_input",
        "plugin_invalid_params",
        "plugin_invalid_schema",
        "invalid_state_value",
    }:
        raise HTTPException(400, code) from None
    if code in {
        "weather_unavailable",
        "weather_stale",
        "weather_city_lookup_unavailable",
        "weather_ip_lookup_unavailable",
        "plugin_disconnected",
        "plugin_rpc_timeout",
        "plugin_rpc_queue_full",
        "plugin_rpc_failed",
        "plugin_internal_error",
        "rpc_method_not_found",
    }:
        raise HTTPException(503, code) from None
    raise HTTPException(409, code) from None


@router.get("/current")
async def current_weather(request: Request):
    svc = service(request)
    require_component(_weather_module(svc), "weather_module_unavailable")
    engine = require_component(getattr(svc, "life_engine", None), "life_engine_unavailable")
    result = await engine.query("weather.read")
    if result.status != "done":
        status = (
            503
            if result.reason
            in {"weather_unavailable", "weather_stale", "plugin_disconnected", "plugin_rpc_timeout"}
            else 409
        )
        raise HTTPException(status, result.reason)
    return result.details


@router.post("/location/cities")
async def weather_cities(request: Request):
    query = await body(request, WeatherCityQuery)
    svc = service(request)
    mod = require_component(_weather_module(svc), "weather_module_unavailable")
    if hasattr(mod, "call_custom_rpc"):
        try:
            return await mod.call_custom_rpc("weather.location.cities", {"query": query.query})
        except Rejected as exc:
            _raise_weather_rpc_http_error(exc)
    try:
        return {"places": await find_cities(mod.http, query.query)}
    except LocationLookupUnavailable:
        raise HTTPException(503, "weather_city_lookup_unavailable") from None


@router.post("/location/detect")
async def weather_detect_location(request: Request):
    svc = service(request)
    mod = require_component(_weather_module(svc), "weather_module_unavailable")
    if hasattr(mod, "call_custom_rpc"):
        try:
            return await mod.call_custom_rpc("weather.location.detect", {})
        except Rejected as exc:
            _raise_weather_rpc_http_error(exc)
    try:
        return await locate_server(mod.http)
    except LocationLookupUnavailable:
        raise HTTPException(503, "weather_ip_lookup_unavailable") from None


@router.put("/location")
@router.delete("/location")
async def weather_set_location(request: Request):
    from hakimi.life_modules_admin import module_detail

    svc = service(request)
    place = await body(request, WeatherLocation) if request.method == "PUT" else None
    async with domain_lock(request, "weather"):
        mod = require_component(_weather_module(svc), "weather_module_unavailable")
        if hasattr(mod, "call_custom_rpc"):
            try:
                if place is not None:
                    await mod.call_custom_rpc("weather.location.set", place.model_dump())
                else:
                    await mod.call_custom_rpc("weather.location.reset", {})
            except Rejected as exc:
                _raise_weather_rpc_http_error(exc)
        else:
            await mod.set_location(place)
        if (engine := getattr(svc, "life_engine", None)) is not None:
            engine.wakeup.set()
        return await module_detail(request, "weather")

async def async_register_panel(hass, **kw):
    hass.data.setdefault("_panels", {})[kw["frontend_url_path"]] = kw

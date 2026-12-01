def async_remove_panel(hass, frontend_url_path):
    hass.data.setdefault("_panels", {}).pop(frontend_url_path, None)

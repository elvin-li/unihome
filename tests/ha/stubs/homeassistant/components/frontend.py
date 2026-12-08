def async_remove_panel(hass, frontend_url_path):
    hass.data.setdefault("_panels", {}).pop(frontend_url_path, None)


def add_extra_js_url(hass, url, es5=False):
    hass.data.setdefault("_extra_js", set()).add(url)


def remove_extra_js_url(hass, url, es5=False):
    hass.data.setdefault("_extra_js", set()).discard(url)

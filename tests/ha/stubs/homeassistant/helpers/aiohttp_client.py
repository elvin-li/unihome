def async_get_clientsession(hass):
    return hass.data.setdefault("_session", object())

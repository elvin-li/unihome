#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
# Maps add-on options to UniHome's environment overrides, then starts the daemon.
# Secrets are passed through the environment only and never echoed.
set -euo pipefail

CONFIG=/config/unihome.yaml

export UNIHOME_LOG_LEVEL="$(bashio::config 'log_level')"
export UNIHOME_HTTP_PORT="$(bashio::config 'http_port')"

if bashio::config.has_value 'http_token'; then
    export UNIHOME_HTTP_TOKEN="$(bashio::config 'http_token')"
    export UNIHOME_HTTP_HOST=0.0.0.0
else
    bashio::log.warning "No http_token set: the HTTP API stays on 127.0.0.1."
    export UNIHOME_HTTP_HOST=127.0.0.1
fi

if bashio::config.has_value 'mqtt_host'; then
    export UNIHOME_MQTT_HOST="$(bashio::config 'mqtt_host')"
    export UNIHOME_MQTT_PORT="$(bashio::config 'mqtt_port')"
    bashio::config.has_value 'mqtt_username' && export UNIHOME_MQTT_USERNAME="$(bashio::config 'mqtt_username')"
    bashio::config.has_value 'mqtt_password' && export UNIHOME_MQTT_PASSWORD="$(bashio::config 'mqtt_password')"
elif bashio::services.available mqtt; then
    export UNIHOME_MQTT_HOST="$(bashio::services mqtt host)"
    export UNIHOME_MQTT_PORT="$(bashio::services mqtt port)"
    export UNIHOME_MQTT_USERNAME="$(bashio::services mqtt username)"
    export UNIHOME_MQTT_PASSWORD="$(bashio::services mqtt password)"
else
    bashio::log.warning "No MQTT broker configured or provided by the Supervisor."
fi

if [ ! -f "${CONFIG}" ]; then
    bashio::log.info "Creating ${CONFIG} from the example; edit it to choose transports."
    cp /usr/share/unihome/config.example.yaml "${CONFIG}"
fi

bashio::log.info "Starting UniHome"
exec unihome run --config "${CONFIG}"

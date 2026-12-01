from homeassistant.components._base import Entity, StrEnum


class SensorDeviceClass(StrEnum):
    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    PM25 = "pm25"
    PM10 = "pm10"
    CO2 = "carbon_dioxide"
    VOLATILE_ORGANIC_COMPOUNDS = "volatile_organic_compounds"
    BATTERY = "battery"
    ILLUMINANCE = "illuminance"
    POWER = "power"
    ENERGY = "energy"
    CURRENT = "current"
    VOLTAGE = "voltage"
    PRESSURE = "pressure"
    ENUM = "enum"
    TIMESTAMP = "timestamp"
    SIGNAL_STRENGTH = "signal_strength"


class SensorStateClass(StrEnum):
    MEASUREMENT = "measurement"
    TOTAL = "total"
    TOTAL_INCREASING = "total_increasing"


class SensorEntity(Entity):
    pass

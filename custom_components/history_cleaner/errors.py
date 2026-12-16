"""Translate expected InfluxDB responses without exposing request data in the panel."""


def classify(status, message):
    text = message.lower()
    if "inmem" in text and "tsi1" in text and "index" in text:
        return "mixed_indexes"
    if status in (401, 403) or "not authorized" in text:
        return "permission"
    return "influx_error"

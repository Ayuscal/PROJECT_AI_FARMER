"""Shared settings for the laptop scripts.

Values come from environment variables so passwords stay out of the code.
Set them once per terminal, e.g. on Windows PowerShell:
    $env:MQTT_USER="laptop"; $env:MQTT_PASSWORD="..."
or on Linux/macOS:
    export MQTT_USER=laptop MQTT_PASSWORD=...
"""
import os

MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "laptop")
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD", "")
NODE_ID = os.getenv("NODE_ID", "node1")
DB_PATH = os.getenv("FARM_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "farm.db"))


def make_client(client_id: str):
    import paho.mqtt.client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASSWORD or None)
    return client

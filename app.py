import json
import os
import threading

import boto3
import pandas as pd
import paho.mqtt.client as mqtt
import streamlit as st
from botocore.exceptions import BotoCoreError, ClientError

st.set_page_config(page_title="Smart Door Security Dashboard", page_icon="🔐", layout="wide")

AWS_REGION = os.getenv("AWS_REGION", "ap-southeast-2")
DYNAMODB_TABLE = os.getenv("DYNAMODB_TABLE", "SmartDoorEvents")

BROKER = "10.221.100.82"          # same broker as the ESP32
EVENT_TOPIC = "smartdoor/door01/events"
CMD_TOPIC = "smartdoor/door01/commands"
PIN_REPLIES = ("SYSTEM ARMED", "SYSTEM DISARMED", "WRONG PIN ATTEMPT")

st.title("🔐 Smart Door Security System")
st.caption("Live event monitoring from your AWS DynamoDB table")


def send_pin(pin):
    """Send the PIN to the ESP32 and wait up to 5 s for its answer."""
    reply = {}
    done = threading.Event()

    def on_connect(client, userdata, flags, rc, props):
        client.subscribe(EVENT_TOPIC, qos=1)

    def on_subscribe(client, userdata, mid, rc_list, props):
        client.publish(CMD_TOPIC, pin, qos=1)   # send only after we are listening

    def on_message(client, userdata, msg):
        try:
            event = json.loads(msg.payload).get("event")
        except (ValueError, AttributeError):
            return
        if event in PIN_REPLIES:
            reply["event"] = event
            done.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    client.connect(BROKER, 1883)
    client.loop_start()
    done.wait(5)
    client.disconnect()
    client.loop_stop()
    return reply.get("event")


# ---------- Backup keypad ----------
st.subheader("🔢 Backup Keypad")

with st.form("pin_form", clear_on_submit=True):
    pin = st.text_input("Enter PIN", type="password", max_chars=8)
    sent = st.form_submit_button("Submit")

if sent and pin:
    try:
        result = send_pin(pin)
    except OSError as error:
        st.error(f"Could not reach the broker: {error}")
    else:
        if result == "SYSTEM DISARMED":
            st.success("✅ Correct PIN: system DISARMED, you can open the door.")
        elif result == "SYSTEM ARMED":
            st.success("✅ Correct PIN: system ARMED.")
        elif result == "WRONG PIN ATTEMPT":
            st.error("❌ Wrong attempt!")
        else:
            st.warning("No reply from the ESP32. Check that it is on and connected.")


# ---------- AWS data ----------
def read_items():
    table = boto3.resource("dynamodb", region_name=AWS_REGION).Table(DYNAMODB_TABLE)
    response = table.scan()
    items = response.get("Items", [])
    while "LastEvaluatedKey" in response:
        response = table.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
        items.extend(response.get("Items", []))
    return items


with st.sidebar:
    st.header("AWS Settings")
    st.write(f"Region: `{AWS_REGION}`")
    st.write(f"Table: `{DYNAMODB_TABLE}`")
    if st.button("🔄 Refresh Now"):
        st.rerun()


@st.fragment(run_every="5s")
def dashboard():
    try:
        items = read_items()
    except (BotoCoreError, ClientError) as error:
        st.error("Could not read DynamoDB table.")
        st.code(str(error))
        return

    if not items:
        st.warning("No events found in DynamoDB.")
        return

    df = pd.DataFrame(items)

    if "timestamp" in df.columns:
        df["_sort_time"] = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
        df = df.sort_values("_sort_time", ascending=False, na_position="last")

    latest = df.iloc[0]

    door_status = "UNKNOWN"
    armed_value = "unknown"
    if "door_status" in df.columns and "armed" in df.columns:
        state_rows = df[df["door_status"].notna() & df["armed"].notna()]
        if not state_rows.empty:
            door_status = str(state_rows.iloc[0]["door_status"]).upper()
            armed_value = str(state_rows.iloc[0]["armed"]).lower()

    if armed_value in ("true", "1", "yes"):
        security = "ARMED"
    elif armed_value in ("false", "0", "no"):
        security = "DISARMED"
    else:
        security = "UNKNOWN"

    st.divider()
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Door Status", door_status)
    c2.metric("Security Status", security)
    c3.metric("Device ID", str(latest.get("device_id", "UNKNOWN")))
    c4.metric("Latest Event", str(latest.get("event", "UNKNOWN")))

    st.subheader("Security Indicators")
    left, right = st.columns(2)
    door_icon = {"OPEN": "🔴", "CLOSED": "🟢"}.get(door_status, "⚪")
    armed_icon = {"ARMED": "🟢", "DISARMED": "🔴"}.get(security, "⚪")
    left.markdown(f"### {door_icon} DOOR {door_status}")
    right.markdown(f"### {armed_icon} SECURITY {security}")

    st.subheader("Event History")
    st.dataframe(df.drop(columns=["_sort_time"], errors="ignore"), hide_index=True)

    st.caption(f"Automatic refresh: every 5 seconds | Records loaded: {len(items)}")


dashboard()

import os
import time

import boto3
import pandas as pd
import streamlit as st
from botocore.exceptions import BotoCoreError, ClientError

st.set_page_config(page_title="Smart Door Security Dashboard", page_icon="🔐", layout="wide")

AWS_REGION = os.getenv("AWS_REGION", "ap-southeast-2")
DYNAMODB_TABLE = os.getenv("DYNAMODB_TABLE", "SmartDoorEvents")

IOT_ENDPOINT = "apc6k6zr0l6j8-ats.iot.ap-southeast-2.amazonaws.com"
CMD_TOPIC = "smartdoor/door01/commands"
PIN_REPLIES = ("SYSTEM ARMED", "SYSTEM DISARMED", "WRONG PIN ATTEMPT")
MODE_ICONS = {"ACTIVE": "⚡", "LIGHT SLEEP": "🌙", "DEEP SLEEP": "💤"}

st.title("🔐 Smart Door Security System")
st.caption("Live event monitoring from your AWS DynamoDB table")


def read_items():
    table = boto3.resource("dynamodb", region_name=AWS_REGION).Table(DYNAMODB_TABLE)
    response = table.scan()
    items = response.get("Items", [])
    while "LastEvaluatedKey" in response:
        response = table.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
        items.extend(response.get("Items", []))
    return items


def send_pin(pin):
    """Send the PIN through AWS IoT and wait for the ESP32's answer in DynamoDB."""
    old_ids = {item.get("event_id") for item in read_items()}
    iot = boto3.client("iot-data", region_name=AWS_REGION,
                       endpoint_url=f"https://{IOT_ENDPOINT}")
    iot.publish(topic=CMD_TOPIC, qos=1, payload=pin)

    for _ in range(10):
        time.sleep(1.5)
        for item in read_items():
            if item.get("event_id") not in old_ids and item.get("event") in PIN_REPLIES:
                return item["event"]
    return None


# ---------- Backup keypad ----------
st.subheader("🔢 Backup Keypad")

with st.form("pin_form", clear_on_submit=True):
    pin = st.text_input("Enter PIN", type="password", max_chars=8)
    sent = st.form_submit_button("Submit")

if sent and pin:
    try:
        result = send_pin(pin)
    except (BotoCoreError, ClientError) as error:
        st.error(f"AWS error: {error}")
    else:
        if result == "SYSTEM DISARMED":
            st.success("✅ Correct PIN: system DISARMED, you can open the door.")
        elif result == "SYSTEM ARMED":
            st.success("✅ Correct PIN: system ARMED.")
        elif result == "WRONG PIN ATTEMPT":
            st.error("❌ Wrong attempt!")
        else:
            st.warning("No reply from the ESP32. It may be asleep: wake it at the door "
                       "or keypad, then try again. Also check the gateway.")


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

    # The mode comes from "MODE ..." event names or the power_mode field.
    # It stays UNKNOWN until the ESP32 has reported a mode at least once.
    power_mode = "UNKNOWN"
    mode_since = None
    names = df["event"].fillna("").astype(str) if "event" in df.columns else None
    reports_mode = "power_mode" in df.columns or (
        names is not None and names.str.startswith("MODE ").any())
    if reports_mode:
        # any event other than "MODE ..." is sent while the board is active
        name = str(latest.get("event", ""))
        power_mode = name[5:] if name.startswith("MODE ") else "ACTIVE"
        mode_since = latest.get("timestamp")

    st.divider()
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Door Status", door_status)
    c2.metric("Security Status", security)
    c3.metric("Power Mode", power_mode)
    c4.metric("Device ID", str(latest.get("device_id", "UNKNOWN")))
    c5.metric("Latest Event", str(latest.get("event", "UNKNOWN")))

    st.subheader("Security Indicators")
    left, middle, right = st.columns(3)
    door_icon = {"OPEN": "🔴", "CLOSED": "🟢"}.get(door_status, "⚪")
    armed_icon = {"ARMED": "🟢", "DISARMED": "🔴"}.get(security, "⚪")
    left.markdown(f"### {door_icon} DOOR {door_status}")
    middle.markdown(f"### {armed_icon} SECURITY {security}")
    right.markdown(f"### {MODE_ICONS.get(power_mode, '⚪')} MODE {power_mode}")
    if mode_since:
        right.caption(f"Last reported: {mode_since}")

    st.subheader("Event History")
    st.dataframe(df.drop(columns=["_sort_time"], errors="ignore"), hide_index=True)

    st.caption(f"Automatic refresh: every 5 seconds | Records loaded: {len(items)}")


dashboard()

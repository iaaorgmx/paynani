#!/usr/bin/env python3
"""PRD #781: Company y Service en el roster y `tipo:` en el aviso de cada canal."""
import pathlib
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root / "harness"))
sys.path.insert(0, str(root / "scripts"))
import event as ev  # noqa: E402
import roster  # noqa: E402
import idle_listener as il  # noqa: E402

assert ev.type_note("Service") == ", tipo: Service"
assert ev.type_note("company") == ", tipo: Company"
for t in ("Human", "AI Agent", "", None, "Robot"):
    assert ev.type_note(t) == "", t

rules = {"status": "active", "file": "rules/banco.md"}
sms = ev.sms_event(device_id="d", message_id="m", e164="+15550001111", raw_sender="+15550001111",
                   sender_name="Banco", text="hola", sent_at="", roster_match=True, local_time="10:00:00",
                   rules=rules, contact_type="Company")
line = sms["notification_text"]
assert "[sms 10:00:00, tipo: Company, reglas: rules/banco.md, roster]" in line, line
sms2 = ev.sms_event(device_id="d", message_id="m", e164="+15550001111", raw_sender="+15550001111",
                    sender_name="Ana", text="hola", sent_at="", roster_match=True, local_time="10:00:00",
                    contact_type="Human")
assert "[sms 10:00:00, roster]" in sms2["notification_text"], sms2["notification_text"]
sms3 = ev.sms_event(device_id="d", message_id="m", e164="+15550001111", raw_sender="+15550001111",
                    sender_name="", text="hola", sent_at="", roster_match=False, local_time="10:00:00",
                    contact_type="Service")
assert "tipo:" not in sms3["notification_text"], sms3["notification_text"]

wa = ev.whatsapp_event(account="wa:1", message_hash="h", e164="+15550001111", lid=None, sender_name="Netflix",
                       kind="text", text="hola", media_label="", sent_at="", roster_match=True,
                       local_time="10:00:00", contact_type="Service")
assert "[whatsapp 10:00:00, tipo: Service, roster]" in wa["notification_text"], wa["notification_text"]

tg = ev.telegram_event(account="tg:1", ref="tg:r", digest="d", sender_name="Netflix", kind="text", text="hola",
                       media_label="", sent_at="", roster_match=True, local_time="10:00:00",
                       contact_type="Service")
assert "[telegram 10:00:00, tipo: Service, roster]" in tg["notification_text"], tg["notification_text"]

p = il.parts("ChatGPT <noreply@chatgpt.example>", "Recibo", "", True, contact_type="Service")
assert ", tipo: Service, roster]" in p["notification_text"], p["notification_text"]
p2 = il.parts("Ana <ana@example.org>", "Hola", "", True, contact_type="Human")
assert "tipo:" not in p2["notification_text"], p2["notification_text"]
p3 = il.parts("X <x@example.org>", "Hola", "", False, contact_type="Service")
assert "tipo:" not in p3["notification_text"], p3["notification_text"]

text = """| Name | Email | Type | Telegram |
|---|---|---|---|
| ChatGPT | noreply@chatgpt.example | Service | 123456 |
"""
with tempfile.TemporaryDirectory() as d:
    f = pathlib.Path(d) / "roster.md"
    f.write_text(text, encoding="utf-8")
    tgr = roster.roster_telegram(f)
    assert tgr["ids"]["123456"]["type"] == "Service", tgr
    entries = roster.roster_entries(f)
    assert entries[0]["columns"].get("type") == "Service", entries
print("test_roster_types: ok")

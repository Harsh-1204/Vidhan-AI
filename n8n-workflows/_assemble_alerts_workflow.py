"""Assemble new-bill-alerts-workflow.json from alerts_email_code.js (valid JSON guaranteed)."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "alerts_email_code.js"), encoding="utf-8") as f:
    JS = f.read()

VERIFY_JS = (
    "const smtp = $json || {};\n"
    "const accepted = Array.isArray(smtp.accepted) ? smtp.accepted : [];\n"
    "const rejected = Array.isArray(smtp.rejected) ? smtp.rejected : [];\n"
    "if (accepted.length === 0 || rejected.length > 0) return [];\n"
    "const built = $('Build alert emails').item.json || {};\n"
    "const nid = built.notification_id;\n"
    "const nids = Array.isArray(built.notification_ids) && built.notification_ids.length ? built.notification_ids : (nid != null ? [nid] : []);\n"
    "if (!nid) return [];\n"
    "return [{ json: { notification_id: nid, notification_ids: nids, message_id: smtp.messageId || null } }];\n"
)

PREP_FAIL_JS = (
    "const built = $('Build alert emails').item.json || {};\n"
    "const nid = built.notification_id;\n"
    "const nids = Array.isArray(built.notification_ids) && built.notification_ids.length ? built.notification_ids : (nid != null ? [nid] : []);\n"
    "if (!nid) return [];\n"
    "const errMsg = ($json && ($json.message || ($json.error && $json.error.message))) || 'SMTP delivery failed';\n"
    "return [{ json: { notification_id: nid, notification_ids: nids, error: String(errMsg).slice(0, 500) } }];\n"
)

wf = {
    "name": "VidhanAI - New Bill & Status Alerts",
    "nodes": [
        {
            "parameters": {"rule": {"interval": [{"field": "hours", "hoursInterval": 1}]}},
            "id": "wf-alerts-01",
            "name": "Every hour",
            "type": "n8n-nodes-base.scheduleTrigger",
            "typeVersion": 1.2,
            "position": [-260, 0],
        },
        {
            "parameters": {
                "method": "POST",
                "url": "http://127.0.0.1:5000/api/check-new-bills",
                "authentication": "genericCredentialType",
                "genericAuthType": "httpHeaderAuth",
                "sendBody": True,
                "specifyBody": "json",
                "jsonBody": "={{ JSON.stringify({ lookback_hours: 25 }) }}",
                "options": {"timeout": 120000},
            },
            "id": "wf-alerts-02",
            "name": "Check backend for alerts",
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [-40, 0],
            "credentials": {
                "httpHeaderAuth": {"name": "VidhanAI Shared Secret"}
            },
        },
        {
            "parameters": {"mode": "runOnceForAllItems", "jsCode": JS},
            "id": "wf-alerts-03",
            "name": "Build alert emails",
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [180, 0],
        },
        {
            "parameters": {
                "resource": "email",
                "operation": "send",
                "fromEmail": "VidhanAI <noreply@example.com>",
                "toEmail": "={{ $json.email }}",
                "subject": "=VidhanAI | {{ $json.subject }}",
                "emailFormat": "html",
                "html": "={{ $json.html }}",
                "options": {"appendAttribution": False},
            },
            "id": "wf-alerts-04",
            "name": "Send email",
            "type": "n8n-nodes-base.emailSend",
            "typeVersion": 2.1,
            "position": [400, 0],
            "onError": "continueErrorOutput",
            "credentials": {
                "smtp": {"name": "SMTP account"}
            },
        },
        {
            "parameters": {"mode": "runOnceForEachItem", "jsCode": VERIFY_JS},
            "id": "wf-alerts-05",
            "name": "Verify & Prepare Callback",
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [620, -60],
        },
        {
            "parameters": {
                "method": "POST",
                "url": "=http://127.0.0.1:5000/api/notifications/{{ $json.notification_id }}/sent",
                "authentication": "genericCredentialType",
                "genericAuthType": "httpHeaderAuth",
                "sendBody": True,
                "specifyBody": "json",
                "jsonBody": "={{ JSON.stringify({ delivery_confirmed: true, message_id: $json.message_id, notification_ids: $json.notification_ids }) }}",
                "options": {"timeout": 10000},
            },
            "id": "wf-alerts-06",
            "name": "Mark notification sent",
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [840, -60],
            "retryOnFail": True,
            "maxTries": 3,
            "waitBetweenTries": 2000,
            "onError": "continueRegularOutput",
            "credentials": {
                "httpHeaderAuth": {"name": "VidhanAI Shared Secret"}
            },
        },
        {
            "parameters": {"mode": "runOnceForEachItem", "jsCode": PREP_FAIL_JS},
            "id": "wf-alerts-07",
            "name": "Prepare failure callback",
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [620, 140],
        },
        {
            "parameters": {
                "method": "POST",
                "url": "=http://127.0.0.1:5000/api/notifications/{{ $json.notification_id }}/failed",
                "authentication": "genericCredentialType",
                "genericAuthType": "httpHeaderAuth",
                "sendBody": True,
                "specifyBody": "json",
                "jsonBody": "={{ JSON.stringify({ error: $json.error, notification_ids: $json.notification_ids }) }}",
                "options": {"timeout": 10000},
            },
            "id": "wf-alerts-08",
            "name": "Mark notification failed",
            "type": "n8n-nodes-base.httpRequest",
            "typeVersion": 4.2,
            "position": [840, 140],
            "onError": "continueRegularOutput",
            "credentials": {
                "httpHeaderAuth": {"name": "VidhanAI Shared Secret"}
            },
        },
    ],
    "connections": {
        "Every hour": {"main": [[{"node": "Check backend for alerts", "type": "main", "index": 0}]]},
        "Check backend for alerts": {"main": [[{"node": "Build alert emails", "type": "main", "index": 0}]]},
        "Build alert emails": {"main": [[{"node": "Send email", "type": "main", "index": 0}]]},
        "Send email": {
            "main": [
                [{"node": "Verify & Prepare Callback", "type": "main", "index": 0}],
                [{"node": "Prepare failure callback", "type": "main", "index": 0}],
            ]
        },
        "Verify & Prepare Callback": {"main": [[{"node": "Mark notification sent", "type": "main", "index": 0}]]},
        "Prepare failure callback": {"main": [[{"node": "Mark notification failed", "type": "main", "index": 0}]]},
    },
    "settings": {"executionOrder": "v1"},
    "active": False,
}

out = os.path.join(HERE, "new-bill-alerts-workflow.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump(wf, f, indent=2, ensure_ascii=False)
print("written", out)

import os
import json
import base64
import requests
from datetime import datetime
from flask import Flask, request, jsonify

app = Flask(__name__)

# ── Environment Variables (set these in Railway dashboard) ──────────────────
CONSUMER_KEY      = os.environ.get("CONSUMER_KEY", "")
CONSUMER_SECRET   = os.environ.get("CONSUMER_SECRET", "")
SHORTCODE         = os.environ.get("SHORTCODE", "")          # Your Paybill / Till
PASSKEY           = os.environ.get("PASSKEY", "")            # Lipa na M-Pesa passkey
CALLBACK_URL      = os.environ.get("CALLBACK_URL", "")       # This server's public URL
ENVIRONMENT       = os.environ.get("ENVIRONMENT", "sandbox") # 'sandbox' or 'production'

BASE_URL = (
    "https://api.safaricom.co.ke"
    if ENVIRONMENT == "production"
    else "https://sandbox.safaricom.co.ke"
)

# ── In-memory payment store (replace with DB for production) ────────────────
payments = []


# ── Helpers ─────────────────────────────────────────────────────────────────
def get_access_token():
    url = f"{BASE_URL}/oauth/v1/generate?grant_type=client_credentials"
    resp = requests.get(url, auth=(CONSUMER_KEY, CONSUMER_SECRET))
    resp.raise_for_status()
    return resp.json()["access_token"]


def generate_password(timestamp: str) -> str:
    raw = f"{SHORTCODE}{PASSKEY}{timestamp}"
    return base64.b64encode(raw.encode()).decode()


# ── Routes ───────────────────────────────────────────────────────────────────
@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "status": "online",
        "service": "M-Pesa Webhook Server",
        "environment": ENVIRONMENT,
        "payments_received": len(payments)
    })


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "timestamp": datetime.utcnow().isoformat()})


# ── STK Push (initiate payment request) ─────────────────────────────────────
@app.route("/stkpush", methods=["POST"])
def stk_push():
    data = request.get_json()
    phone  = data.get("phone")   # e.g. 2547XXXXXXXX
    amount = data.get("amount")
    ref    = data.get("account_reference", "Payment")
    desc   = data.get("transaction_desc", "Payment")

    if not phone or not amount:
        return jsonify({"error": "phone and amount are required"}), 400

    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    token     = get_access_token()
    password  = generate_password(timestamp)

    payload = {
        "BusinessShortCode": SHORTCODE,
        "Password":          password,
        "Timestamp":         timestamp,
        "TransactionType":   "CustomerPayBillOnline",
        "Amount":            int(amount),
        "PartyA":            phone,
        "PartyB":            SHORTCODE,
        "PhoneNumber":       phone,
        "CallBackURL":       f"{CALLBACK_URL}/callback",
        "AccountReference":  ref,
        "TransactionDesc":   desc,
    }

    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = requests.post(f"{BASE_URL}/mpesa/stkpush/v1/processrequest",
                         json=payload, headers=headers)
    return jsonify(resp.json()), resp.status_code


# ── M-Pesa Callback (Safaricom posts here after payment) ────────────────────
@app.route("/callback", methods=["POST"])
def callback():
    data = request.get_json(force=True)
    print("M-Pesa Callback received:", json.dumps(data, indent=2))

    try:
        body      = data["Body"]["stkCallback"]
        result    = body["ResultCode"]
        checkout  = body["CheckoutRequestID"]

        if result == 0:
            # Payment successful — extract metadata
            items = {i["Name"]: i.get("Value")
                     for i in body["CallbackMetadata"]["Item"]}
            record = {
                "status":          "SUCCESS",
                "amount":          items.get("Amount"),
                "receipt":         items.get("MpesaReceiptNumber"),
                "phone":           items.get("PhoneNumber"),
                "transaction_date": str(items.get("TransactionDate")),
                "checkout_id":     checkout,
                "timestamp":       datetime.utcnow().isoformat(),
            }
        else:
            record = {
                "status":      "FAILED",
                "result_code": result,
                "description": body.get("ResultDesc"),
                "checkout_id": checkout,
                "timestamp":   datetime.utcnow().isoformat(),
            }

        payments.append(record)
        print("Recorded payment:", record)

    except Exception as e:
        print("Error parsing callback:", e)

    # Safaricom expects this exact response
    return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200


# ── View all recorded payments ───────────────────────────────────────────────
@app.route("/payments", methods=["GET"])
def list_payments():
    return jsonify({"count": len(payments), "payments": payments})


# ── C2B Validation (optional — enable in Daraja portal) ─────────────────────
@app.route("/c2b/validation", methods=["POST"])
def c2b_validation():
    data = request.get_json(force=True)
    print("C2B Validation:", data)
    return jsonify({"ResultCode": "0", "ResultDesc": "Accepted"})


# ── C2B Confirmation ─────────────────────────────────────────────────────────
@app.route("/c2b/confirmation", methods=["POST"])
def c2b_confirmation():
    data = request.get_json(force=True)
    print("C2B Confirmation:", data)
    record = {
        "status":    "C2B_CONFIRMED",
        "amount":    data.get("TransAmount"),
        "receipt":   data.get("TransID"),
        "phone":     data.get("MSISDN"),
        "account":   data.get("BillRefNumber"),
        "timestamp": datetime.utcnow().isoformat(),
    }
    payments.append(record)
    return jsonify({"ResultCode": "0", "ResultDesc": "Accepted"})


# ── Entry point ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)

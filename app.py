import os
import json
from datetime import datetime
import streamlit as st
from dotenv import load_dotenv
from pymongo import MongoClient
from google import genai
from google.genai import types
from pydantic import BaseModel

load_dotenv()

st.set_page_config(page_title="TallyAI Cloud", page_icon="🧾", layout="centered")

# --- MongoDB & Gemini Setup ---
@st.cache_resource
def get_db():
    client = MongoClient(os.getenv("MONGO_URI"))
    return client["tally_saas"]

db = get_db()
genai_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

# --- Structured Output Schema ---
class InvoiceData(BaseModel):
    supplier_name: str
    invoice_no: str
    invoice_date: str
    taxable_value: float
    cgst: float
    sgst: float
    round_off: float
    grand_total: float

def extract_invoice(file_bytes: bytes, mime_type: str) -> dict:
    prompt = """
    Extract GST purchase invoice details accurately.
    - supplier_name: Legal/trade name of the seller
    - invoice_no: Invoice/Bill number
    - invoice_date: Date in YYYYMMDD format (if unclear, use 20260401)
    - taxable_value: Total taxable amount before GST
    - cgst: Total CGST amount (0 if IGST/none)
    - sgst: Total SGST amount (0 if IGST/none)
    - round_off: Round off amount (can be negative, 0 if none)
    - grand_total: Final invoice total
    """
    response = genai_client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=[
            types.Part.from_bytes(data=file_bytes, mime_type=mime_type),
            prompt
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=InvoiceData,
            temperature=0.1,
        ),
    )
    return json.loads(response.text)

# --- Sidebar: License Key Verification ---
st.sidebar.title("🔐 Client Login")
license_key = st.sidebar.text_input("License Key daalein", value="DEMO-01").strip()

client_doc = None
if license_key:
    client_doc = db["clients"].find_one({"license_key": license_key, "status": "active"})

if not client_doc:
    st.title("🧾 TallyAI Cloud Sync")
    st.error("Valid License Key daalein (Testing ke liye: DEMO-01)")
    st.stop()

st.sidebar.success(f"Active: {client_doc.get('client_name', license_key)}")

# --- Main UI ---
st.title("🧾 AI Invoice to TallyPrime")
st.caption("Kahin se bhi bill upload karein — office PC ke Tally mein apne aap sync hoga.")

uploaded_file = st.file_uploader(
    "Bill Upload karein (PDF, JPG, PNG)",
    type=["pdf", "jpg", "jpeg", "png"]
)

if uploaded_file:
    if st.button("✨ AI se Bill Scan Karein", type="primary", use_container_width=True):
        with st.spinner("Gemini AI bill padh raha hai..."):
            try:
                data = extract_invoice(uploaded_file.getvalue(), uploaded_file.type)
                st.session_state["extracted_bill"] = data
            except Exception as e:
                st.error(f"Scan error: {e}")

# --- Review & Send to MongoDB Queue ---
if "extracted_bill" in st.session_state:
    bill = st.session_state["extracted_bill"]
    st.subheader("📋 Details Verify Karein")

    with st.form("verify_form"):
        col1, col2 = st.columns(2)
        supplier = col1.text_input("Supplier Name", value=bill["supplier_name"])
        inv_no = col2.text_input("Invoice No", value=bill["invoice_no"])
        
        c1, c2, c3 = st.columns(3)
        tally_date = c1.text_input("Tally Date (YYYYMMDD)", value="20260401")
        taxable = c2.number_input("Taxable Value", value=float(bill["taxable_value"]), step=1.0)
        grand_total = c3.number_input("Grand Total", value=float(bill["grand_total"]), step=1.0)

        g1, g2, g3 = st.columns(3)
        cgst = g1.number_input("CGST", value=float(bill["cgst"]), step=1.0)
        sgst = g2.number_input("SGST", value=float(bill["sgst"]), step=1.0)
        round_off = g3.number_input("Round Off", value=float(bill["round_off"]), step=0.01)

        submitted = st.form_submit_button("🚀 Send to Tally Queue", use_container_width=True)
        if submitted:
            db["invoices"].insert_one({
                "license_key": license_key,
                "supplier_name": supplier.strip(),
                "invoice_no": inv_no.strip(),
                "tally_date": tally_date.strip(),
                "taxable_value": taxable,
                "cgst": cgst,
                "sgst": sgst,
                "round_off": round_off,
                "grand_total": grand_total,
                "status": "pending",
                "created_at": datetime.utcnow()
            })
            del st.session_state["extracted_bill"]
            st.success("✅ Bill Tally Queue mein chala gaya! PC Connector ise abhi Tally mein daal dega.")
            st.rerun()

# --- Live Sync Status ---
st.divider()
col_h, col_r = st.columns([4, 1])
col_h.subheader("📡 Recent Bills Status")
if col_r.button("🔄 Refresh"):
    st.rerun()

recent_bills = list(db["invoices"].find({"license_key": license_key}).sort("created_at", -1).limit(10))
if recent_bills:
    for b in recent_bills:
        badge = "✅ Synced to Tally" if b["status"] == "synced" else "⏳ Pending (Waiting for PC)"
        st.write(f"**{b['supplier_name']}** | Bill: `{b['invoice_no']}` | ₹{b['grand_total']} — **{badge}**")
else:
    st.info("Abhi tak koi bill upload nahi hua hai.")
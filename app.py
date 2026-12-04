import os
import json
import base64
from datetime import datetime
from dotenv import load_dotenv
import streamlit as st
import requests
from PIL import Image
from google import genai
from google.genai import types
from pydantic import BaseModel, Field
from xml.sax.saxutils import escape

# Load environment variables from .env
load_dotenv()

HISTORY_FILE = "pushed_invoices.json"


# 1. Structured Output Schema for Gemini Vision
class BillData(BaseModel):
    seller_name: str = Field(
        description="Name of the Seller / Supplier company issuing the invoice (usually at the top header), NOT the Buyer / M/S / Billed To party."
    )
    seller_gstin: str = Field(
        default="",
        description="GSTIN of the seller if visible, else empty string.",
    )
    invoice_number: str = Field(description="Unique Invoice or Bill Number.")
    invoice_date: str = Field(description="Invoice date as printed on the bill.")
    taxable_amount: float = Field(description="Total taxable value before GST.")
    cgst_amount: float = Field(description="Total CGST amount.")
    sgst_amount: float = Field(description="Total SGST amount.")
    total_amount: float = Field(description="Final Grand Total payable amount.")


# 2. Helper Functions for Duplicate Check & Tally Status
def load_history() -> list:
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def save_to_history(seller: str, inv_no: str, amount: float, tally_date: str):
    history = load_history()
    history.append(
        {
            "seller": seller.strip(),
            "invoice_number": inv_no.strip(),
            "amount": amount,
            "tally_date": tally_date,
            "pushed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    )
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)


def is_duplicate_invoice(seller: str, inv_no: str) -> bool:
    history = load_history()
    for entry in history:
        if (
            entry["seller"].lower() == seller.strip().lower()
            and entry["invoice_number"].lower() == inv_no.strip().lower()
        ):
            return True
    return False


def check_tally_connection(url: str = "http://localhost:9000") -> bool:
    try:
        res = requests.get(url, timeout=2)
        return res.status_code == 200
    except Exception:
        return False


# 3. TallyPrime XML Generator & HTTP Push
def push_to_tally(
    party: str,
    inv_no: str,
    tally_date: str,
    taxable: float,
    cgst: float,
    sgst: float,
    round_off: float,
    total: float,
) -> str:
    tally_url = "http://localhost:9000"
    safe_party = escape(party.strip())
    safe_inv = escape(inv_no.strip())

    # Step A: Auto-create Sundry Creditor Ledger (Tally ignores if already exists)
    ledger_xml = f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC><REPORTNAME>All Masters</REPORTNAME></REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <LEDGER NAME="{safe_party}" ACTION="Create">
            <NAME>{safe_party}</NAME>
            <PARENT>Sundry Creditors</PARENT>
            <ISBILLWISEON>Yes</ISBILLWISEON>
          </LEDGER>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""

    requests.post(tally_url, data=ledger_xml.encode("utf-8"), timeout=5)

    # Dynamic Round-off Ledger Entry (handles both positive & negative paise adjustment)
    round_off_xml = ""
    if round(round_off, 2) != 0:
        is_debit = "Yes" if round_off > 0 else "No"
        amt = -abs(round_off) if round_off > 0 else abs(round_off)
        round_off_xml = f"""
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Round Off</LEDGERNAME>
              <ISDEEMEDPOSITIVE>{is_debit}</ISDEEMEDPOSITIVE>
              <AMOUNT>{amt:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>"""

    cgst_xml = (
        f"""
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Input CGST</LEDGERNAME>
              <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
              <AMOUNT>{-abs(cgst):.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>"""
        if cgst > 0
        else ""
    )

    sgst_xml = (
        f"""
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Input SGST</LEDGERNAME>
              <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
              <AMOUNT>{-abs(sgst):.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>"""
        if sgst > 0
        else ""
    )

    # Step B: Push Balanced Purchase Voucher
    voucher_xml = f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <VOUCHER VCHTYPE="Purchase" ACTION="Create" OBJVIEW="Accounting Voucher View">
            <DATE>{tally_date}</DATE>
            <VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>
            <REFERENCE>{safe_inv}</REFERENCE>
            <PARTYLEDGERNAME>{safe_party}</PARTYLEDGERNAME>
            <PERSISTEDVIEW>Accounting Voucher View</PERSISTEDVIEW>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>{safe_party}</LEDGERNAME>
              <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
              <AMOUNT>{abs(total):.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Purchase A/c</LEDGERNAME>
              <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
              <AMOUNT>{-abs(taxable):.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>{cgst_xml}{sgst_xml}{round_off_xml}
          </VOUCHER>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""

    res = requests.post(tally_url, data=voucher_xml.encode("utf-8"), timeout=5)
    return res.text


# 4. Streamlit Web Application UI
st.set_page_config(page_title="AI Invoice to TallyPrime", page_icon="🧾", layout="wide")

st.title("🧾 AI Invoice-to-TallyPrime Automation")
st.caption("Automated OCR & PDF extraction, GST & Round-Off balancing, and direct XML voucher posting to TallyPrime.")

api_key = os.getenv("GEMINI_API_KEY")
tally_online = check_tally_connection()

with st.sidebar:
    st.header("System Status")
    if api_key:
        st.success("Gemini API: Connected (.env)")
    else:
        st.error("Gemini API: Missing in .env")

    if tally_online:
        st.success("TallyPrime Server: Online (Port 9000)")
    else:
        st.warning("TallyPrime Server: Offline (Open Tally & enable Port 9000)")

    st.divider()
    st.header("Voucher Settings")
    edu_mode = st.checkbox("Educational Mode Override (Date: 1-Apr-2026)", value=True)
    allow_duplicate = st.checkbox("Allow Duplicate Invoice Override", value=False)

    st.divider()
    history_data = load_history()
    st.metric("Total Vouchers Pushed", len(history_data))

uploaded_file = st.file_uploader(
    "Upload Purchase Invoice (JPG, JPEG, PNG, PDF)", type=["jpg", "jpeg", "png", "pdf"]
)

if uploaded_file:
    col1, col2 = st.columns([1, 1.1], gap="large")
    is_pdf = uploaded_file.type == "application/pdf"

    with col1:
        st.subheader("Source Invoice")
        if is_pdf:
            base64_pdf = base64.b64encode(uploaded_file.getvalue()).decode("utf-8")
            pdf_display = f'<iframe src="data:application/pdf;base64,{base64_pdf}" width="100%" height="620" type="application/pdf"></iframe>'
            st.markdown(pdf_display, unsafe_allow_html=True)
        else:
            image = Image.open(uploaded_file)
            st.image(image, use_container_width=True)

    with col2:
        st.subheader("Extracted Accounting Data")
        if st.button("1. Extract Data with AI", type="primary", use_container_width=True):
            if not api_key:
                st.error("GEMINI_API_KEY not found in .env file.")
            else:
                with st.spinner("Analyzing invoice line items and tax structure..."):
                    try:
                        client = genai.Client(api_key=api_key)
                        prompt = (
                            "You are an expert Indian accounting assistant. Extract purchase invoice details from this document. "
                            "CRITICAL RULE: Extract the SELLER / SUPPLIER company name (the vendor issuing the bill, usually at the very top), "
                            "and DO NOT extract the Buyer / Customer / 'M/S' / 'Billed To' name. "
                            "If IGST is charged instead of CGST & SGST, split the IGST amount equally (50-50) into cgst_amount and sgst_amount. "
                            "If no GST is present, set cgst_amount and sgst_amount to 0."
                        )

                        if is_pdf:
                            file_content = types.Part.from_bytes(
                                data=uploaded_file.getvalue(),
                                mime_type="application/pdf",
                            )
                        else:
                            file_content = Image.open(uploaded_file)

                        response = client.models.generate_content(
                            model="gemini-3.5-flash-lite",
                            contents=[file_content, prompt],
                            config=types.GenerateContentConfig(
                                response_mime_type="application/json",
                                response_schema=BillData,
                            ),
                        )
                        st.session_state["bill"] = BillData.model_validate_json(response.text)
                    except Exception as e:
                        st.error(f"AI Extraction Failed: {e}")

        if "bill" in st.session_state:
            b = st.session_state["bill"]

            party = st.text_input("Supplier / Vendor Ledger Name", value=b.seller_name)
            c_inv, c_date = st.columns(2)
            with c_inv:
                inv_no = st.text_input("Invoice Number", value=b.invoice_number)
            with c_date:
                st.text_input("Printed Invoice Date", value=b.invoice_date, disabled=True)

            c1, c2 = st.columns(2)
            with c1:
                taxable = st.number_input("Taxable Value (₹)", value=float(b.taxable_amount), step=1.0)
                cgst = st.number_input("Input CGST (₹)", value=float(b.cgst_amount), step=1.0)
            with c2:
                sgst = st.number_input("Input SGST (₹)", value=float(b.sgst_amount), step=1.0)
                total = st.number_input("Grand Total (₹)", value=float(b.total_amount), step=1.0)

            round_off = round(total - (taxable + cgst + sgst), 2)
            tally_date = "20260401" if edu_mode else "20260402"

            st.info(
                f"**Auto Round-Off:** ₹{round_off:+.2f}  |  **Target Voucher Date:** {tally_date}  |  **Status:** Balanced"
            )

            duplicate_found = is_duplicate_invoice(party, inv_no)
            if duplicate_found and not allow_duplicate:
                st.warning(
                    f"Duplicate Alert: Invoice '{inv_no}' from '{party}' has already been pushed to Tally. "
                    "Enable 'Allow Duplicate Invoice Override' in the sidebar to push again."
                )

            if st.button(
                "2. Post Voucher to TallyPrime 🚀",
                use_container_width=True,
                disabled=(duplicate_found and not allow_duplicate),
            ):
                try:
                    reply = push_to_tally(
                        party, inv_no, tally_date, taxable, cgst, sgst, round_off, total
                    )
                    if "<CREATED>1</CREATED>" in reply:
                        save_to_history(party, inv_no, total, tally_date)
                        st.success(
                            f"Success! Purchase Voucher for '{party}' (₹{total:,.2f}) has been posted to TallyPrime."
                        )
                    else:
                        st.error("TallyPrime rejected the XML payload. Server response:")
                        st.code(reply)
                except Exception as e:
                    st.error(
                        f"Connection Error: Could not reach TallyPrime at localhost:9000. Ensure Tally is open. ({e})"
                    )
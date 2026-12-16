import streamlit as st
import pandas as pd
import plotly.express as px
from datetime import datetime, timedelta
from streamlit_gsheets import GSheetsConnection

# --- 1. GLOBAL SETTINGS & CLOUD ENGINE ---
#st.set_page_config(page_title="2026 dashy", layout="wide")

# Establish connection once for the entire app
conn = st.connection("gsheets", type=GSheetsConnection)

# --- 2. SPENDING NOTES (reimbursements etc. kept out of the expense table) ---
NOTES_SHEET = "spending_notes"

def show_notes_tab():
    st.subheader("Spending Notes")
    st.caption("Things to remember that don't belong in the expense table, e.g. amounts you'll get reimbursed for.")

    try:
        notes_df = conn.read(worksheet=NOTES_SHEET, ttl="1m")
    except Exception as e:
        # Never write when the read failed, or we'd overwrite existing notes with an empty list
        st.error(
            f"Couldn't load the '{NOTES_SHEET}' tab from Google Sheets. "
            f"Make sure it exists with 'date' and 'note' as the headers in row 1. ({e})"
        )
        return

    notes_df = notes_df.dropna(how="all") if notes_df is not None else pd.DataFrame()
    for col in ["date", "note"]:
        if col not in notes_df.columns:
            notes_df[col] = ""
    notes_df = notes_df[["date", "note"]].fillna("").reset_index(drop=True)

    with st.form("notes_form", clear_on_submit=True):
        note_in = st.text_input("New note", placeholder="e.g., ₹450 cab to airport, office will reimburse")
        if st.form_submit_button("Add") and note_in.strip():
            new_row = pd.DataFrame([{"date": str(datetime.now().date()), "note": note_in.strip()}])
            conn.update(worksheet=NOTES_SHEET, data=pd.concat([notes_df, new_row], ignore_index=True))
            st.cache_data.clear()
            st.rerun()

    if notes_df.empty:
        st.info("No notes yet.")
        return

    # Newest first; each note has its own delete button
    for idx in reversed(notes_df.index):
        row = notes_df.loc[idx]
        parsed = pd.to_datetime(row["date"], errors="coerce")
        date_label = parsed.strftime("%d %b") if pd.notna(parsed) else str(row["date"])
        n_col1, n_col2 = st.columns([11, 1])
        n_col1.markdown(f"- **{date_label}:** {row['note']}" if date_label else f"- {row['note']}")
        if n_col2.button("✕", key=f"del_note_{idx}", help="Delete note"):
            conn.update(worksheet=NOTES_SHEET, data=notes_df.drop(idx).reset_index(drop=True))
            st.cache_data.clear()
            st.rerun()

# --- 3. QUICK EXPENSE ENTRY ---
EXPENSE_SHEET = "Expenses"
EXPENSE_COLUMNS = ["Date", "Name", "Amount", "Category", "Comment"]
QUICK_ADD_COUNT = 6


def append_expense(row):
    """Append a single row to the Expenses sheet instead of rewriting the whole sheet."""
    try:
        ws = conn.client._select_worksheet(worksheet=EXPENSE_SHEET)
    except Exception:
        ws = None

    if ws is not None:
        headers = [h for h in ws.row_values(1) if h] or EXPENSE_COLUMNS
        ws.append_row([row.get(h, "") for h in headers], value_input_option="USER_ENTERED")
    else:
        # Fallback: the old full rewrite, in case the connection's internals change
        df = conn.read(worksheet=EXPENSE_SHEET, ttl=0)
        conn.update(worksheet=EXPENSE_SHEET, data=pd.concat([df, pd.DataFrame([row])], ignore_index=True))

    st.cache_data.clear()
    st.session_state.flash = f"Logged {row['Name'] or row['Category']}: ₹{row['Amount']:,.2f} ({row['Date']})"


def sheet_date(d):
    """Format a date the way the sheet already stores them (M/D/YYYY, en_US locale)."""
    return f"{d.month}/{d.day}/{d.year}"


def selected_expense_date():
    when = st.session_state.get("exp_when") or "Today"
    today = datetime.now().date()
    if when == "Yesterday":
        return today - timedelta(days=1)
    if when == "Pick date":
        return st.session_state.get("exp_date_pick") or today
    return today


def autofill_from_history(df_all):
    """When an item name you've used before is typed, fill in its last category (and amount, if blank)."""
    name = (st.session_state.get("exp_name") or "").strip().lower()
    if not name or df_all.empty:
        return
    matches = df_all[df_all["Name"].astype(str).str.strip().str.lower() == name]
    if matches.empty:
        return
    last = matches.iloc[0]  # df_all is sorted newest first
    if pd.notna(last["Category"]):
        st.session_state.exp_cat = last["Category"]
    if st.session_state.get("exp_amt") is None and pd.notna(last["Amount"]):
        st.session_state.exp_amt = float(last["Amount"])


def log_from_form():
    name = (st.session_state.get("exp_name") or "").strip()
    amount = st.session_state.get("exp_amt")
    category = (st.session_state.get("exp_cat") or "").strip()
    if amount is None or not category:
        st.session_state.form_error = "Enter an amount and pick a category."
        return
    append_expense({
        "Date": sheet_date(selected_expense_date()),
        "Name": name,
        "Amount": amount,
        "Category": category.lower(),
        "Comment": (st.session_state.get("exp_comment") or "").strip(),
    })
    # Clear the fields for the next entry; the date choice stays so you can backfill a day quickly
    st.session_state.exp_name = ""
    st.session_state.exp_amt = None
    st.session_state.exp_cat = None
    st.session_state.exp_comment = ""


def log_quick_add(combos):
    label = st.session_state.get("exp_quick")
    st.session_state.exp_quick = None
    if label not in combos:
        return
    name, amount, category = combos[label]
    append_expense({
        "Date": sheet_date(selected_expense_date()),
        "Name": name,
        "Amount": amount,
        "Category": category,
        "Comment": "",
    })


def frequent_expenses(df_all):
    """Most-repeated name/amount/category combos, labelled for one-tap logging."""
    if df_all.empty:
        return {}
    df = df_all.dropna(subset=["Name", "Amount", "Category"])
    df = df[df["Name"].astype(str).str.strip() != ""]
    counts = df.groupby(["Name", "Amount", "Category"]).size().sort_values(ascending=False)
    counts = counts[counts >= 2].head(QUICK_ADD_COUNT)
    return {f"{name} ₹{amount:g}": (name, float(amount), category) for (name, amount, category) in counts.index}


def show_add_expense(df_all):
    sb = st.sidebar
    sb.markdown("---")
    sb.subheader("Log New Expense/Income")

    if "flash" in st.session_state:
        st.toast(st.session_state.pop("flash"), icon="✅")

    sb.segmented_control("Date", ["Today", "Yesterday", "Pick date"], default="Today", key="exp_when")
    if st.session_state.get("exp_when") == "Pick date":
        sb.date_input("Pick a date", value=datetime.now().date(), key="exp_date_pick", label_visibility="collapsed")

    combos = frequent_expenses(df_all)
    if combos:
        sb.pills("Quick add (one tap logs it)", list(combos), key="exp_quick",
                 on_change=log_quick_add, args=(combos,))

    existing_cats = sorted(df_all["Category"].dropna().astype(str).unique().tolist()) if not df_all.empty else []

    sb.text_input("Item Name", key="exp_name", placeholder="e.g. chai",
                  on_change=autofill_from_history, args=(df_all,))
    # Negative amounts are income
    sb.number_input("Amount (₹)", value=None, step=10.0, key="exp_amt", placeholder="0")
    sb.selectbox("Category", existing_cats, index=None, key="exp_cat", accept_new_options=True,
                 placeholder="Pick or type a new one")
    sb.text_input("Comment", key="exp_comment")

    sb.button("Log Transaction", type="primary", use_container_width=True, on_click=log_from_form)
    if "form_error" in st.session_state:
        sb.error(st.session_state.pop("form_error"))


# --- 4. THE SPENDING PAGE MODULE ---
def show_spending_page():
    st.title("2026 spending")
    
    # Define loader inside the page scope to avoid NameErrors
    def load_spending_data():
        df =  conn.read(worksheet="Expenses", ttl="1m")
        # format='mixed' copes with rows written in different date styles (e.g. 12/14/2026 and 2026-12-15)
        df['Date'] = pd.to_datetime(df['Date'], format='mixed').dt.date
        df = df.sort_values(by='Date', ascending=False)
        return df

    df_all = load_spending_data()

    # Sidebar: Data Entry
    show_add_expense(df_all)

    tab_dash, tab_notes = st.tabs(["Dashboard", "Notes"])

    with tab_notes:
        show_notes_tab()

    # Dashboard Logic
    # --- UPDATED MONTHLY FILTER LOGIC ---
    with tab_dash:
        if not df_all.empty:
            # 1. Convert Date column to datetime objects
            df_all['Date'] = pd.to_datetime(df_all['Date'])
        
            # 2. Extract unique Month-Year strings for the dropdown
            df_all['Month_Year'] = df_all['Date'].dt.strftime('%B %Y')
            available_months = df_all.sort_values('Date', ascending=False)['Month_Year'].unique().tolist()
        
            st.sidebar.markdown("---")
            selected_month = st.sidebar.selectbox("📅 Select Month to View", available_months)
        
            df_filtered = df_all[df_all['Month_Year'] == selected_month]
            df_personal = df_filtered[df_filtered['Category'] != 'sponsored']
        
            c1, c2, c3 = st.columns(3)
            today = datetime.now()
            weekly_sum = df_personal[df_personal['Date'] >= (today - timedelta(days=today.weekday()))]['Amount'].sum()
        
            c1.metric(f"Weekly (Current)", f"₹{weekly_sum:,.2f}")
            c2.metric(f"Total {selected_month}", f"₹{df_personal['Amount'].sum():,.2f}")
        
            sponsored_sum = df_filtered[df_filtered['Category'] == 'sponsored']['Amount'].sum()
            c3.metric("Sponsored Total", f"₹{sponsored_sum:,.2f}")
        
            st.markdown("---")
            st.subheader(f"Breakdown for {selected_month}")
        
            # Pie Chart automatically uses filtered data
            if not df_personal.empty:
                st.plotly_chart(px.pie(df_personal[df_personal['Amount'] > 0], 
                                       values='Amount', names='Category', hole=0.5), width='stretch')
        
            st.subheader(f"Log: {selected_month}")
            edited_df = st.data_editor(
                df_filtered, 
                num_rows="dynamic", 
                width='stretch',
                hide_index=True,
                key="spending_editor"
            )
            if st.button("Save Changes & Sync to Cloud"):
                # Get the rows that aren't currently being edited (sponsored/other months)
                # This prevents overwriting data from other months
                df_others = df_all[~df_all.index.isin(df_filtered.index)]
                final_df = pd.concat([edited_df, df_others], ignore_index=True)
            
                # Sync to Google Sheets
                conn.update(worksheet="Expenses", data=final_df)
            
                # Clear cache so the next view is fresh
                st.cache_data.clear() 
            
                st.success("Cloud Updated!")
                st.rerun()

# --- MAIN NAVIGATION ---
st.sidebar.title("navigation")
selection = st.sidebar.radio("Select Portal:", ["Spending Portal"])

if selection == "Spending Portal":
    show_spending_page()
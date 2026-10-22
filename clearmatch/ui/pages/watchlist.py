"""Watchlist: every designated person ClearMatch screens against, newest first."""
import json

import pandas as pd
import streamlit as st

from clearmatch import db

st.header("Watchlist")
rows = db.fetch_all("SELECT entry_id, primary_name, aliases, dob, nationality, id_numbers, reference, list_name, "
                    "source_notice, added_at FROM watchlist ORDER BY added_at DESC")
if not rows:
    st.info("The watchlist is empty.")
    st.stop()
for r in rows:
    r["aliases"] = ", ".join(json.loads(r["aliases"] or "[]"))
    r["id_numbers"] = ", ".join(json.loads(r["id_numbers"] or "[]"))
st.caption(f"{len(rows)} entries")
st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
             column_config={"entry_id": "Entry", "primary_name": "Name", "aliases": "Also known as", "dob": "Date of birth",
                            "nationality": "Nationality", "id_numbers": "ID numbers", "reference": "Reference",
                            "list_name": "List", "source_notice": "Source notice", "added_at": "Added"})

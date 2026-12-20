"""Read deployment secrets from Streamlit Cloud, with local env fallback."""
import os

def get_secret(name, default=""):
    """Return a secret from Streamlit Secrets or environment variables."""
    try:
        import streamlit as st
        value = st.secrets.get(name, None)
        if value is not None:
            return str(value).strip()
    except Exception:
        # Streamlit may not be initialized or secrets may be unavailable locally.
        pass
    return os.getenv(name, default).strip()

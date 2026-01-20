import streamlit as st


def render_custom_css():
    """Render custom CSS for the Streamlit application."""
    st.markdown(
        """
    <style>
        .status-running { color: #00cc00; font-weight: bold; }
        .status-idle { color: #888888; }
        .status-error { color: #ff4444; font-weight: bold; }
        .stButton > button { width: 100%; }
        .countdown-text {
            font-size: 48px;
            font-weight: bold;
            text-align: center;
            color: #ff4444;
            padding: 10px;
            background: rgba(255, 68, 68, 0.1);
            border-radius: 8px;
            margin: 5px 0;
        }
        .countdown-container {
            display: flex;
            align-items: center;
            justify-content: center;
            min-height: 80px;
        }
        /* Recording View full-screen styles */
        .recording-view-container {
            width: 100%;
            padding: 16px;
        }
        .recording-status-badge {
            display: inline-block;
            padding: 4px 12px;
            border-radius: 16px;
            font-weight: bold;
            font-size: 14px;
            margin-bottom: 8px;
        }
        .badge-recording {
            background: #ff4444;
            color: white;
            animation: pulse 1.5s infinite;
        }
        .badge-paused {
            background: #ffaa00;
            color: black;
        }
        .badge-idle {
            background: #888888;
            color: white;
        }
        @keyframes pulse {
            0% { opacity: 1; }
            50% { opacity: 0.7; }
            100% { opacity: 1; }
        }
    </style>
    """,
        unsafe_allow_html=True,
    )

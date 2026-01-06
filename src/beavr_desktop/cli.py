import os
import sys

from streamlit.web import cli as stcli


def main():
    """Wrapper to run the streamlit app from a script entry point."""
    # Find the app.py file relative to this script
    app_path = os.path.join(os.path.dirname(__file__), "ui", "app.py")
    sys.argv = ["streamlit", "run", app_path, "--logger.level=debug"] + sys.argv[1:]
    sys.exit(stcli.main())


if __name__ == "__main__":
    main()

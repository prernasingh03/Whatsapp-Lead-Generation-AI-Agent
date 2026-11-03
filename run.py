"""Start the agent: python run.py  ->  http://localhost:8000"""
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    # threaded so the dashboard stays responsive while the AI works
    app.run(host=os.getenv("HOST", "127.0.0.1"), port=port, threaded=True, debug=False)
